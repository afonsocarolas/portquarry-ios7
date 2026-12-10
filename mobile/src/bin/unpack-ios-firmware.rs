// Unpacks the root file system of a restore IPSW other than iPhone3,1 10A403, such as an
// iOS 7 build, so its files can be studied. The result cannot start a guest session.
use portquarry_mobile::{unpack_ipsw, InstallStage};
use std::io;
use std::path::Path;
use std::time::{Duration, Instant};

fn main() {
    if let Err(error) = run() {
        eprintln!("unpack-ios-firmware: {error}");
        std::process::exit(1);
    }
}

fn run() -> io::Result<()> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let [source, destination] = args.as_slice() else {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "usage: PQ_FIRMWARE_KEY=<hex> unpack-ios-firmware <restore.ipsw> <new destination>",
        ));
    };
    let key = std::env::var("PQ_FIRMWARE_KEY").map_err(io::Error::other)?;
    let mut last = Instant::now();
    unpack_ipsw(
        Path::new(source),
        &key,
        Path::new(destination),
        &std::env::temp_dir(),
        true,
        |stage, done, total| {
            if last.elapsed() < Duration::from_secs(1) && done != total {
                return;
            }
            last = Instant::now();
            let name = match stage {
                InstallStage::Verify => "Verifying",
                InstallStage::Decrypt => "Decrypting",
                InstallStage::Unpack => "Unpacking",
            };
            eprintln!("{name} {:3}%", done * 100 / total.max(1));
        },
    )
}
