package dev.portquarry.android;

import java.io.IOException;

final class NativeRuntime {
    static {
        System.loadLibrary("portquarry_mobile");
    }

    private NativeRuntime() {}

    interface InstallProgress {
        void update(int stage, double fraction);
    }

    static native void nativeImport(int fd, String destination) throws IOException;
    static native void nativeInstallIpsw(int fd, String key, String destination, String scratch,
                                         InstallProgress progress) throws IOException;
    static native void nativeOpen(String firmwareRoot, String executable, String data) throws IOException;
    static native void nativeOpenIpa(String firmwareRoot, String archive, String scratch, String data) throws IOException;
    static native int[] nativeRender(int timeoutMillis) throws IOException;
    static native void nativeTouch(int phase, float x, float y);
    static native boolean nativeReturnHome() throws IOException;
    static native void nativeClose();
}
