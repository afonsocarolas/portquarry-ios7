use crate::bsd::{Files, EINVAL, ENOMEM, ETIMEDOUT};
use crate::events::EventWait;
use crate::mach::{Mach, KERN_OPERATION_TIMED_OUT, KERN_TERMINATED, THREAD_PORT};
use crate::vm::Vm;
use pqcpu::cpu::{Cpu, State};
use pqcpu::mem::{Memory, PAGE_SIZE, PROT_R, PROT_W};
use pqcpu::{state_reg_write, REG_PC_INTERWORK};
use std::collections::{HashMap, VecDeque};
use std::time::Instant;

const WORKER_STACK: u32 = 512 * 1024;
const MAX_WORKERS: usize = 512;
const PTHREAD_START_CUSTOM: u32 = 0x01000000;
const OVERCOMMIT: u32 = 0x10000;
const REUSE: u32 = 0x20000;
const NEWSPI: u32 = 0x40000;
const SEQUENCE_MASK: u32 = 0xffffff00;
const SEQUENCE_STEP: u32 = 0x100;
const MUTEX_FIRST_FIT: u32 = 0x80;
const MUTEX_GRANTED: u32 = 0x03;
const MUTEX_PREPOST: u32 = 0x02;

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum Action {
    Continue,
    Yield,
    ReturnWorker,
    Terminate,
    WaitSemaphore(SemaphoreWait),
    WaitEvents(EventWait),
    WaitMutex { address: u32, generation: u32 },
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) struct SemaphoreWait {
    pub(crate) port: u32,
    pub(crate) deadline: Option<Instant>,
    pub(crate) bsd: bool,
}

#[derive(Clone, Copy)]
pub(crate) struct Thread {
    pub(crate) id: u32,
    pub(crate) port: u32,
    pub(crate) signal_mask: u32,
    pub(crate) name: [u8; 63],
    worker_stack: Option<u32>,
}

struct Registration {
    thread_entry: u32,
    worker_entry: u32,
    pthread_size: u32,
}

#[derive(Default)]
struct WorkQueue {
    pending: [VecDeque<(u32, u32)>; 4],
    idle: Vec<(Thread, State)>,
    workers: usize,
}

#[derive(Default)]
struct Mutex {
    prepost: Option<u32>,
    waiters: VecDeque<(u32, Thread, State)>,
}

impl Mutex {
    fn grant(&self, sequence: u32) -> u32 {
        self.waiters
            .iter()
            .map(|(generation, _, _)| *generation)
            .chain([sequence])
            .max_by_key(|generation| generation.wrapping_sub(sequence) & SEQUENCE_MASK)
            .unwrap()
            | MUTEX_GRANTED
    }
}

impl WorkQueue {
    fn can_dispatch(&self) -> bool {
        (!self.idle.is_empty() || self.workers < MAX_WORKERS)
            && self.pending.iter().any(|queue| !queue.is_empty())
    }
}

pub(crate) struct Scheduler {
    pub(crate) current: Thread,
    initial: State,
    next_id: u32,
    registration: Option<Registration>,
    ready: VecDeque<(Thread, State)>,
    semaphores: VecDeque<(SemaphoreWait, Thread, State)>,
    events: VecDeque<(EventWait, Thread, State)>,
    mutexes: HashMap<u32, Mutex>,
    workqueue: Option<WorkQueue>,
}

impl Scheduler {
    pub(crate) fn new(initial: State) -> Self {
        Self {
            current: Thread {
                id: 1,
                port: THREAD_PORT,
                signal_mask: 0,
                name: [0; 63],
                worker_stack: None,
            },
            initial,
            next_id: 2,
            registration: None,
            ready: VecDeque::new(),
            semaphores: VecDeque::new(),
            events: VecDeque::new(),
            mutexes: HashMap::new(),
            workqueue: None,
        }
    }

    pub(crate) fn has_runnable(&self) -> bool {
        !self.ready.is_empty() || self.workqueue.as_ref().is_some_and(WorkQueue::can_dispatch)
    }

    pub(crate) fn earliest_deadline(&self) -> Option<Instant> {
        self.semaphores
            .iter()
            .filter_map(|(wait, _, _)| wait.deadline)
            .chain(self.events.iter().filter_map(|(wait, _, _)| wait.deadline))
            .min()
    }

    pub(crate) fn resume_events(&mut self, files: &mut Files, memory: &mut Memory) {
        let now = Instant::now();
        self.events.retain_mut(|(wait, thread, context)| {
            let result = files.poll_queue(memory, wait);
            if result == Ok(0) && !wait.deadline.is_some_and(|deadline| deadline <= now) {
                return true;
            }
            context.c = result.is_err();
            context.r[0] = result.unwrap_or_else(|error| error);
            self.ready.push_back((*thread, *context));
            false
        });
    }

    pub(crate) fn resume_semaphores(&mut self, mach: &Mach) {
        let now = Instant::now();
        self.semaphores.retain_mut(|(wait, thread, context)| {
            let error = if !mach.has_semaphore(wait.port) {
                if wait.bsd {
                    EINVAL
                } else {
                    KERN_TERMINATED
                }
            } else if wait.deadline.is_some_and(|deadline| deadline <= now) {
                if wait.bsd {
                    ETIMEDOUT
                } else {
                    KERN_OPERATION_TIMED_OUT
                }
            } else {
                return true;
            };
            context.r[0] = error;
            if wait.bsd {
                context.c = true;
            }
            self.ready.push_back((*thread, *context));
            false
        });
    }

    pub(crate) fn signal_semaphore(&mut self, port: u32, target: Option<u32>, all: bool) -> bool {
        let mut signaled = false;
        self.semaphores.retain(|(wait, thread, context)| {
            if (signaled && !all)
                || wait.port != port
                || target.is_some_and(|target| thread.port != target)
            {
                return true;
            }
            self.ready.push_back((*thread, *context));
            signaled = true;
            false
        });
        signaled
    }

    pub(crate) fn register(
        &mut self,
        thread_entry: u32,
        worker_entry: u32,
        pthread_size: u32,
    ) -> Result<u32, u32> {
        if self.registration.is_some() || !(1..=64 * 1024).contains(&pthread_size) {
            return Err(EINVAL);
        }
        self.registration = Some(Registration {
            thread_entry,
            worker_entry,
            pthread_size,
        });
        Ok(0)
    }

    pub(crate) fn psynch_mutex(
        &mut self,
        waiting: bool,
        address: u32,
        lock: u32,
        unlock: u32,
        flags: u32,
    ) -> Result<(u32, Action), u32> {
        if address == 0 || !address.is_multiple_of(4) {
            return Err(EINVAL);
        }
        let lock = lock & SEQUENCE_MASK;
        let unlock = unlock & SEQUENCE_MASK;
        let first_fit = flags & MUTEX_FIRST_FIT != 0;
        let mutex = self.mutexes.entry(address).or_default();
        if waiting {
            if mutex
                .prepost
                .is_some_and(|pending| first_fit || pending == lock)
            {
                mutex.prepost = None;
                let value = mutex.grant(lock);
                if mutex.waiters.is_empty() {
                    self.mutexes.remove(&address);
                }
                return Ok((value, Action::Continue));
            }
            if !first_fit
                && mutex
                    .waiters
                    .iter()
                    .any(|(generation, _, _)| *generation == lock)
            {
                return Err(16); // EBUSY, duplicate waiter in the same generation.
            }
            return Ok((
                0,
                Action::WaitMutex {
                    address,
                    generation: lock,
                },
            ));
        }
        let next = unlock.wrapping_add(SEQUENCE_STEP) & SEQUENCE_MASK;
        if let Some(index) = mutex
            .waiters
            .iter()
            .position(|(generation, _, _)| first_fit || *generation == next)
        {
            let (generation, thread, mut state) = mutex.waiters.remove(index).unwrap();
            state.r[0] = mutex.grant(generation);
            state.c = false;
            self.ready.push_back((thread, state));
            if mutex.waiters.is_empty() && mutex.prepost.is_none() {
                self.mutexes.remove(&address);
            }
            return Ok((0, Action::Continue));
        }
        mutex.prepost = Some(if first_fit { lock } else { next });
        Ok((
            if first_fit { lock | MUTEX_PREPOST } else { 0 },
            Action::Continue,
        ))
    }

    pub(crate) fn open_workqueue(&mut self) -> Result<u32, u32> {
        if self
            .registration
            .as_ref()
            .is_none_or(|value| value.worker_entry == 0)
        {
            return Err(EINVAL);
        }
        self.workqueue.get_or_insert_with(WorkQueue::default);
        Ok(0)
    }

    pub(crate) fn workqueue_operation(
        &mut self,
        operation: u32,
        item: u32,
        count: u32,
        priority: u32,
    ) -> Result<Action, u32> {
        if operation == 0x10 {
            return Ok(Action::Continue); // WQOPS_QUEUE_NEWSPISUPP can precede workq_open.
        }
        let queue = self.workqueue.as_mut().ok_or(EINVAL)?;
        if operation == 4 && self.current.worker_stack.is_some() {
            return Ok(Action::ReturnWorker);
        }
        let category = (priority & !OVERCOMMIT) as usize;
        let pending = queue.pending.get_mut(category).ok_or(EINVAL)?;
        match operation {
            1 if item != 0 => pending.push_back((item, 0)),
            0x20 if item == 0 && (1..=MAX_WORKERS as u32).contains(&count) => {
                pending.extend(std::iter::repeat_n((0, priority | NEWSPI), count as usize));
            }
            _ => return Err(EINVAL),
        }
        Ok(Action::Yield)
    }

    pub(crate) fn create_thread(
        &mut self,
        machine: &mut Cpu,
        vm: &mut Vm,
        mach: &mut Mach,
        [function, argument, size, custom_pthread, flags]: [u32; 5],
    ) -> Result<u32, u32> {
        let registration = self.registration.as_ref().ok_or(EINVAL)?;
        let entry = registration.thread_entry;
        if entry == 0 || function == 0 {
            return Err(EINVAL);
        }
        let (stack, pthread) = if flags & PTHREAD_START_CUSTOM != 0 {
            if size < 32 || custom_pthread == 0 {
                return Err(EINVAL);
            }
            (size, custom_pthread)
        } else {
            if size < PAGE_SIZE {
                return Err(EINVAL);
            }
            let base = reserve_stack(&mut machine.mem, vm, size, registration.pthread_size)?;
            (base + size, base + size)
        };
        let thread = self.allocate_thread(mach, None)?;
        let context = thread_start(
            self.initial,
            entry,
            stack,
            [pthread, thread.port, function, argument, size, flags],
            false,
        );
        self.ready.push_back((thread, context));
        Ok(pthread)
    }

    pub(crate) fn switch(
        &mut self,
        action: Action,
        cpu: &mut Cpu,
        vm: &mut Vm,
        mach: &mut Mach,
    ) -> Result<bool, u32> {
        match action {
            Action::Continue => return Ok(true),
            Action::Yield => self.ready.push_back((self.current, cpu.st)),
            Action::ReturnWorker => self
                .workqueue
                .as_mut()
                .unwrap()
                .idle
                .push((self.current, cpu.st)),
            Action::Terminate => {
                if self.current.worker_stack.is_some() {
                    self.workqueue.as_mut().unwrap().workers -= 1;
                }
            }
            Action::WaitSemaphore(wait) => self.semaphores.push_back((wait, self.current, cpu.st)),
            Action::WaitEvents(wait) => self.events.push_back((wait, self.current, cpu.st)),
            Action::WaitMutex {
                address,
                generation,
            } => self.mutexes.entry(address).or_default().waiters.push_back((
                generation,
                self.current,
                cpu.st,
            )),
        }
        // Returning a worker can immediately make another pending job runnable.
        self.dispatch(cpu, vm, mach)
    }

    pub(crate) fn dispatch(
        &mut self,
        cpu: &mut Cpu,
        vm: &mut Vm,
        mach: &mut Mach,
    ) -> Result<bool, u32> {
        let next = self
            .take_worker(cpu, vm, mach)?
            .or_else(|| self.ready.pop_front());
        let Some((thread, mut context)) = next else {
            return Ok(false);
        };
        if self.current.id != thread.id {
            context.excl_valid = false;
        }
        self.current = thread;
        cpu.st = context;
        Ok(true)
    }

    fn allocate_thread(
        &mut self,
        mach: &mut Mach,
        worker_stack: Option<u32>,
    ) -> Result<Thread, u32> {
        let id = self.next_id;
        let next = id.checked_add(1).ok_or(ENOMEM)?;
        let port = mach.new_thread_port().ok_or(ENOMEM)?;
        self.next_id = next;
        Ok(Thread {
            id,
            port,
            signal_mask: 0,
            name: [0; 63],
            worker_stack,
        })
    }

    fn take_worker(
        &mut self,
        cpu: &mut Cpu,
        vm: &mut Vm,
        mach: &mut Mach,
    ) -> Result<Option<(Thread, State)>, u32> {
        let Some(queue) = self.workqueue.as_mut().filter(|value| value.can_dispatch()) else {
            return Ok(None);
        };
        let registration = self.registration.as_ref().unwrap();
        let (entry, pthread_size) = (registration.worker_entry, registration.pthread_size);
        let priority = queue
            .pending
            .iter()
            .position(|priority| !priority.is_empty())
            .unwrap();
        let reused = !queue.idle.is_empty();
        let (thread, state) = if let Some(idle) = queue.idle.pop() {
            idle
        } else {
            let stack = reserve_stack(&mut cpu.mem, vm, WORKER_STACK, pthread_size)?;
            let thread = self.allocate_thread(mach, Some(stack))?;
            self.workqueue.as_mut().unwrap().workers += 1;
            (thread, self.initial)
        };
        let (item, flags) = self.workqueue.as_mut().unwrap().pending[priority]
            .pop_front()
            .unwrap();
        let stack = thread.worker_stack.unwrap();
        let pthread = stack + WORKER_STACK;
        let flags = if flags == 0 {
            u32::from(reused)
        } else {
            flags | if reused { REUSE } else { 0 }
        };
        let state = thread_start(
            state,
            entry,
            pthread,
            [pthread, thread.port, stack, item, flags, 0],
            reused,
        );
        Ok(Some((thread, state)))
    }
}

fn reserve_stack(
    memory: &mut Memory,
    vm: &mut Vm,
    size: u32,
    pthread_size: u32,
) -> Result<u32, u32> {
    let total = size.checked_add(PAGE_SIZE + pthread_size).ok_or(ENOMEM)?;
    let guard = vm.allocate(memory, total, (PROT_R | PROT_W) as u32)?;
    let protected = memory.protect(guard, u64::from(PAGE_SIZE), 0);
    debug_assert!(protected);
    Ok(guard + PAGE_SIZE)
}

fn thread_start(
    mut state: State,
    entry: u32,
    stack: u32,
    registers: [u32; 6],
    reuse_tls: bool,
) -> State {
    if !reuse_tls {
        state.tls_ro = 0;
    }
    state.it = 0;
    state.excl_valid = false;
    state.r[..registers.len()].copy_from_slice(&registers);
    state.r[13] = (stack - 16) & !15;
    state.r[14] = 0;
    state_reg_write(&mut state, REG_PC_INTERWORK, u64::from(entry));
    state
}
