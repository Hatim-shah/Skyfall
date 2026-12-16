use std::{env, fs, path::PathBuf, process::Command};

fn main() {
    println!("cargo:rerun-if-changed=packaging/Skyfall.ico");
    println!("cargo:rerun-if-changed=packaging/Skyfall.rc");
    if env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows") {
        return;
    }

    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let gnu = env::var("CARGO_CFG_TARGET_ENV").as_deref() == Ok("gnu");
    let resource = out.join(if gnu { "icon.o" } else { "icon.res" });
    let mut compiler = if gnu {
        let mut cmd = Command::new("windres");
        cmd.args(["Skyfall.rc", "-O", "coff", "-o"]).arg(&resource);
        cmd
    } else {
        // Cargo can locate MSVC even outside a Developer Command Prompt.
        // Find the SDK resource compiler there too when rc.exe is off PATH.
        let sdk = env::var_os("ProgramFiles(x86)")
            .map(PathBuf::from)
            .unwrap_or_default()
            .join("Windows Kits/10/bin");
        let rc = fs::read_dir(sdk)
            .into_iter()
            .flatten()
            .filter_map(Result::ok)
            .map(|entry| entry.path().join("x64/rc.exe"))
            .filter(|path| path.is_file())
            .max()
            .unwrap_or_else(|| "rc.exe".into());
        let mut cmd = Command::new(rc);
        cmd.args(["/nologo", "/fo"]).arg(&resource).arg("Skyfall.rc");
        cmd
    };
    let status = compiler
        .current_dir("packaging")
        .status()
        .expect("could not run the Windows resource compiler");
    assert!(status.success(), "failed to compile the Skyfall icon");
    println!(
        "cargo:rustc-link-arg-bin=skyfall-windows={}",
        resource.display()
    );
}
