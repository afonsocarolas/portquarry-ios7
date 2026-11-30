use crate::macho::word;
use pqcpu::mem::Memory;
use std::collections::{HashMap, VecDeque};

const HOST_PORT: u32 = 0x103;
const TASK_PORT: u32 = 0x10b;
const THREAD_PORT: u32 = 0x10f;
const BOOTSTRAP_PORT: u32 = 0x113;
const SYSTEM_CLOCK_PORT: u32 = 0x117;
const CALENDAR_CLOCK_PORT: u32 = 0x11b;
const HOST_INFO: u32 = 200;
const HOST_GET_CLOCK_SERVICE: u32 = 206;
const TASK_GET_SPECIAL_PORT: u32 = 3409;
const HEADER_SIZE: usize = 24;
const MAX_MESSAGE: u32 = 1024 * 1024;
const QUEUE_LIMIT: usize = 5;
const NDR: [u8; 8] = [0, 0, 0, 0, 1, 0, 0, 0];
const MEMORY_SIZE: u32 = 512 * 1024 * 1024;

const SEND: u32 = 1;
const RECEIVE: u32 = 2;
const RECEIVE_LARGE: u32 = 4;
const SEND_TIMEOUT: u32 = 0x10;
const RECEIVE_TIMEOUT: u32 = 0x100;
const SEND_INVALID_DATA: u32 = 0x10000002;
const SEND_INVALID_DEST: u32 = 0x10000003;
const SEND_TIMED_OUT: u32 = 0x10000004;
const RECEIVE_INVALID_NAME: u32 = 0x10004002;
const RECEIVE_TIMED_OUT: u32 = 0x10004003;
const RECEIVE_TOO_LARGE: u32 = 0x10004004;
const RECEIVE_INVALID_DATA: u32 = 0x10004008;

pub(crate) struct Mach {
    next_port: u32,
    replies: HashMap<u32, VecDeque<Vec<u8>>>,
}

impl Mach {
    pub(crate) fn new() -> Self {
        Self {
            next_port: 0x203,
            replies: HashMap::new(),
        }
    }

    pub(crate) fn trap(
        &mut self,
        number: i32,
        registers: &[u32; 16],
        memory: &mut Memory,
    ) -> Option<u32> {
        Some(match number {
            -26 => {
                let name = self.next_port;
                self.next_port = name.checked_add(4)?;
                self.replies.insert(name, VecDeque::new());
                name
            }
            -27 => THREAD_PORT,
            -28 => TASK_PORT,
            -29 => HOST_PORT,
            -31 => self.message(registers[..5].try_into().unwrap(), memory),
            -89 => {
                let timebase = [1, 0, 0, 0, 1, 0, 0, 0];
                if memory.write_raw(registers[0], &timebase) {
                    0
                } else {
                    1
                } // KERN_INVALID_ADDRESS
            }
            _ => return None,
        })
    }

    fn message(
        &mut self,
        [address, options, send_size, receive_size, receive_name]: [u32; 5],
        memory: &mut Memory,
    ) -> u32 {
        if options & !(SEND | RECEIVE | RECEIVE_LARGE | SEND_TIMEOUT | RECEIVE_TIMEOUT) != 0
            || options & (SEND | RECEIVE) == 0
        {
            return if options & SEND != 0 {
                SEND_INVALID_DATA
            } else {
                RECEIVE_INVALID_DATA
            };
        }
        if options & SEND != 0 {
            if !(HEADER_SIZE as u32..=MAX_MESSAGE).contains(&send_size) || send_size % 4 != 0 {
                return SEND_INVALID_DATA;
            }
            let mut request = vec![0; send_size as usize];
            if !memory.read_raw(address, &mut request) {
                return SEND_INVALID_DATA;
            }
            if let Err(error) = self.send(&request) {
                return error;
            }
        }
        if options & RECEIVE == 0 {
            return 0;
        }
        let Some(queue) = self.replies.get_mut(&receive_name) else {
            return RECEIVE_INVALID_NAME;
        };
        let Some(reply) = queue.front() else {
            // Thread parking is handled by the scheduler once it owns this receive queue.
            return RECEIVE_TIMED_OUT;
        };
        if (receive_size as usize) < reply.len() {
            let size = word(reply, 4).to_le_bytes();
            if options & RECEIVE_LARGE == 0 {
                queue.pop_front();
            }
            if receive_size >= 8
                && !address
                    .checked_add(4)
                    .is_some_and(|pointer| memory.write_raw(pointer, &size))
            {
                return RECEIVE_INVALID_DATA;
            }
            return RECEIVE_TOO_LARGE;
        }
        if !memory.write_raw(address, reply) {
            return RECEIVE_INVALID_DATA;
        }
        queue.pop_front();
        0
    }

    fn send(&mut self, request: &[u8]) -> Result<(), u32> {
        let destination = word(request, 8);
        if !matches!(destination, HOST_PORT | TASK_PORT | THREAD_PORT) {
            return Err(SEND_INVALID_DEST);
        }
        if word(request, 0) != 0x1513 {
            return Err(SEND_INVALID_DATA);
        }
        let reply_port = word(request, 12);
        let queue = self.replies.get_mut(&reply_port).ok_or(SEND_INVALID_DATA)?;
        if queue.len() >= QUEUE_LIMIT {
            return Err(SEND_TIMED_OUT);
        }
        let message_id = word(request, 20);
        let body = &request[HEADER_SIZE..];
        let mut reply = vec![0; HEADER_SIZE];
        let mut reply_bits = 18u32 << 8;
        if (destination, message_id) == (HOST_PORT, HOST_INFO) {
            if body.len() != 16 {
                return Err(SEND_INVALID_DATA);
            }
            reply.extend(NDR);
            let words: &[u32] = match word(body, 8) {
                1 => &[1, 1, MEMORY_SIZE, 12, 9, 0, 1, 1, 1, 1, MEMORY_SIZE, 0],
                5 => &[80, 64, 52, 31, 0, 0, 0, 127],
                _ => &[],
            };
            if body[..8] != NDR || words.is_empty() {
                reply.extend(4u32.to_le_bytes()); // KERN_INVALID_ARGUMENT
            } else {
                let count = word(body, 12).min(words.len() as u32);
                reply.extend(0u32.to_le_bytes());
                reply.extend(count.to_le_bytes());
                for word in &words[..count as usize] {
                    reply.extend(word.to_le_bytes());
                }
            }
        } else if matches!(
            (destination, message_id),
            (HOST_PORT, HOST_GET_CLOCK_SERVICE) | (TASK_PORT, TASK_GET_SPECIAL_PORT)
        ) {
            if body.len() != 12 {
                return Err(SEND_INVALID_DATA);
            }
            let port = match (destination, word(body, 8)) {
                (TASK_PORT, 4) => Some(BOOTSTRAP_PORT),
                (HOST_PORT, 0) => Some(SYSTEM_CLOCK_PORT),
                (HOST_PORT, 1) => Some(CALENDAR_CLOCK_PORT),
                _ => None,
            };
            if let Some(port) = port.filter(|_| body[..8] == NDR) {
                reply_bits |= 0x80000000;
                reply.extend(1u32.to_le_bytes());
                reply.extend(port.to_le_bytes());
                reply.extend([0, 0, 0, 0, 0, 0, 17, 0]); // Inline port descriptor, MOVE_SEND.
            } else {
                reply.extend(NDR);
                reply.extend(4u32.to_le_bytes());
            }
        } else {
            reply.extend(NDR);
            reply.extend((-303i32).to_le_bytes()); // MIG_BAD_ID
        }
        let size = reply.len() as u32;
        reply[0..4].copy_from_slice(&reply_bits.to_le_bytes());
        reply[4..8].copy_from_slice(&size.to_le_bytes());
        reply[12..16].copy_from_slice(&reply_port.to_le_bytes());
        reply[20..24].copy_from_slice(&message_id.wrapping_add(100).to_le_bytes());
        reply.extend(0u32.to_le_bytes()); // MACH_MSG_TRAILER_FORMAT_0
        reply.extend(8u32.to_le_bytes());
        queue.push_back(reply);
        Ok(())
    }
}
