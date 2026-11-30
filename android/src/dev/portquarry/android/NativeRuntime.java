package dev.portquarry.android;

import java.io.IOException;

final class NativeRuntime {
    static {
        System.loadLibrary("portquarry_mobile");
    }

    private NativeRuntime() {}

    static native void nativeImport(int fd, String destination) throws IOException;
    static native void nativeOpen(String firmwareRoot, String executable) throws IOException;
    static native void nativeOpenIpa(String firmwareRoot, String archive, String scratch) throws IOException;
    static native int[] nativeRender(int timeoutMillis) throws IOException;
    static native void nativeTouch(int phase, float x, float y);
    static native void nativeClose();
}
