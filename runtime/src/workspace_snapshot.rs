use crate::{mach::Mach, vm::Vm, DisplayFrame};
use pqcpu::cpu::{Cpu, State};
use pqcpu::mem::PAGE_SIZE;
use pqcpu::{state_reg_write, REG_PC_INTERWORK};
use sha2::{Digest, Sha256};
use std::io;

// SpringBoard and IOSurface from the verified iPhone3,1 build 10A403.
const ZOOM_DOWN_START: u32 = 0x189a2a;
const ZOOM_DOWN_END: u32 = 0x189a2e;
const SNAPSHOT_RETURN: u32 = 0x18e53a;
const IOSURFACE_LOOKUP: u32 = 0x356a65dd;
const SPRINGBOARD_SHA256: &str = "2d4681440248d5f916e0c95ce8c517921f22c54b75c2d6c0ea9d9a1d0c1f4a8e";

#[derive(Default)]
pub(crate) struct WorkspaceSnapshot {
    pub(crate) frame: Option<DisplayFrame>,
    stub: u32,
    zoom_thread: Option<u32>,
    saved: Option<(u32, State)>,
    surface: Option<u32>,
}

impl WorkspaceSnapshot {
    pub(crate) fn supports(executable: &[u8], bytes: &[u8]) -> bool {
        executable == b"/System/Library/CoreServices/SpringBoard.app/SpringBoard"
            && format!("{:x}", Sha256::digest(bytes)) == SPRINGBOARD_SHA256
    }

    pub(crate) fn install(&mut self, cpu: &mut Cpu, vm: &mut Vm) -> io::Result<()> {
        let stub = vm
            .allocate(&mut cpu.mem, PAGE_SIZE, 3)
            .map_err(snapshot_error)?;
        if !cpu.mem.write_raw(stub, &[0, 0xbf]) || !cpu.mem.protect(stub, u64::from(PAGE_SIZE), 5) {
            return Err(io::Error::other(
                "cannot install the SpringBoard snapshot trampoline",
            ));
        }
        self.stub = stub;
        for address in [ZOOM_DOWN_START, ZOOM_DOWN_END, SNAPSHOT_RETURN, stub] {
            cpu.breaks.insert(address);
            cpu.mark(address);
        }
        Ok(())
    }

    pub(crate) fn on_break(
        &mut self,
        cpu: &mut Cpu,
        mach: &mut Mach,
        vm: &mut Vm,
        thread: u32,
    ) -> io::Result<bool> {
        if self.stub == 0 {
            return Ok(false);
        }
        match cpu.st.r[15] {
            ZOOM_DOWN_START => self.zoom_thread = Some(thread),
            ZOOM_DOWN_END if self.zoom_thread == Some(thread) => self.zoom_thread = None,
            ZOOM_DOWN_END => (),
            SNAPSHOT_RETURN => {
                if self.zoom_thread == Some(thread) && self.saved.is_none() && cpu.st.r[0] == 0 {
                    if let Some(frame) = self.frame.take() {
                        let surface = mach
                            .workspace_snapshot_surface(self.surface, &frame, vm, &mut cpu.mem)
                            .map_err(snapshot_error)?;
                        self.surface = Some(surface);
                        let transform: Vec<_> = [1.0f32, 0.0, 0.0, 1.0, 0.0, 0.0]
                            .into_iter()
                            .flat_map(f32::to_le_bytes)
                            .collect();
                        let stack = cpu.st.r[13].checked_add(0x30).ok_or_else(|| {
                            io::Error::other("invalid SpringBoard snapshot stack")
                        })?;
                        if !cpu.mem.write_raw(stack, &transform) {
                            return Err(io::Error::other("invalid SpringBoard snapshot transform"));
                        }
                        self.saved = Some((thread, cpu.st));
                        cpu.st.r[0] = surface;
                        cpu.st.r[14] = self.stub | 1;
                        state_reg_write(&mut cpu.st, REG_PC_INTERWORK, u64::from(IOSURFACE_LOOKUP));
                        return Ok(true);
                    }
                }
            }
            address if address == self.stub => {
                let surface = cpu.st.r[0];
                let (_, state) = self
                    .saved
                    .take()
                    .filter(|&(caller, _)| caller == thread)
                    .ok_or_else(|| io::Error::other("unexpected snapshot trampoline return"))?;
                cpu.st = state;
                cpu.st.r[0] = surface;
            }
            _ => return Ok(false),
        }
        cpu.skip_break = true;
        Ok(true)
    }
}

fn snapshot_error(status: u32) -> io::Error {
    io::Error::other(format!(
        "cannot create the SpringBoard snapshot ({status:#010x})"
    ))
}
