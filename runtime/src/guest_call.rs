use pqcpu::cpu::Cpu;
use pqcpu::{state_reg_write, REG_PC_INTERWORK};
use std::io;

/// Scratch space below the interrupted ARMv7 frame and a stack aligned for guest calls.
#[derive(Clone, Copy)]
pub(crate) struct GuestStack(u32);

impl GuestStack {
    pub(crate) fn from_cpu(cpu: &Cpu) -> io::Result<Self> {
        let stack = cpu.st.r[13]
            .checked_sub(0x400)
            .ok_or_else(|| io::Error::other("guest call stack underflow"))?;
        Ok(Self(stack & !7))
    }

    pub(crate) fn scratch(self) -> u32 {
        self.0 + 0x200
    }

    pub(crate) fn call(
        self,
        cpu: &mut Cpu,
        function: u32,
        arguments: &[u32],
        return_address: u32,
    ) -> io::Result<()> {
        let (registers, rest) = arguments.split_at(arguments.len().min(4));
        let stack = self
            .0
            .checked_sub(rest.len() as u32 * 4)
            .ok_or_else(|| io::Error::other("guest call arguments overflowed the stack"))?
            & !7;
        for (index, argument) in rest.iter().enumerate() {
            if !cpu
                .mem
                .write_raw(stack + index as u32 * 4, &argument.to_le_bytes())
            {
                return Err(io::Error::other("cannot write guest call arguments"));
            }
        }
        cpu.st.r[..registers.len()].copy_from_slice(registers);
        cpu.st.r[13] = stack;
        cpu.st.r[14] = return_address | 1;
        state_reg_write(&mut cpu.st, REG_PC_INTERWORK, u64::from(function));
        Ok(())
    }
}
