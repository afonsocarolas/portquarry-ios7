use pqcpu::{cpu::Cpu, native};

/// The verified iOS 6 cache's alert and key-click calls normally contact the system sound daemon.
/// Complete the silent operations immediately, and report sound creation as unavailable.
pub(crate) fn install(cpu: &mut Cpu) {
    let operations: &[(u32, &[u32])] = &[
        (
            native::SYSTEM_SOUND_SILENT,
            &[
                0x37753464, // AudioServicesPlaySystemSound
                0x37752d70, // AudioServicesPlayAlertSound
                0x377534a0, // AudioServicesPlaySoundWithBehavior
                0x377534bc, // AudioServicesPlaySystemSoundWithVibration
                0x37753610, // AudioServicesStartSystemSound
                0x3775364c, // AudioServicesStopSystemSound
                0x37754084, // AudioServicesDisposeSystemSoundID
                0x37754f08, // AudioServicesAddSystemSoundCompletion
                0x377552b8, // AudioServicesRemoveSystemSoundCompletion
            ],
        ),
        (
            native::SYSTEM_SOUND_CREATE_UNAVAILABLE,
            &[
                0x377539f4, // AudioServicesCreateSystemSoundID
                0x3775388c, // AudioServicesCreateSystemSoundIDWithPath
            ],
        ),
        (
            native::SYSTEM_SOUND_UNAVAILABLE,
            &[
                0x37754424, // AudioServicesGetProperty
                0x37754300, // AudioServicesGetPropertyInfo
                0x3775498c, // AudioServicesSetProperty
            ],
        ),
    ];
    for &(routine, addresses) in operations {
        for &address in addresses {
            cpu.natives.insert(address, routine);
            cpu.mark(address);
        }
    }
}
