package dev.portquarry.android;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.SharedPreferences;
import android.database.Cursor;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.RectF;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.ParcelFileDescriptor;
import android.provider.OpenableColumns;
import android.text.InputType;
import android.util.Log;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.view.WindowInsets;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.util.Locale;
import java.util.UUID;

public final class MainActivity extends Activity {
    private static final String TAG = "PortQuarry";
    private static final int OPEN_ARCHIVE = 1;
    private static final String FIRMWARE_KEY = "firmware";
    private static final int PIXEL_WIDTH = 640;
    private static final int PIXEL_HEIGHT = 960;
    private static final int GUEST_WIDTH = 320;
    private static final int GUEST_HEIGHT = 480;

    private final HandlerThread guestThread = new HandlerThread("PortQuarry guest");
    private final Runnable tick = this::renderNext;
    private Handler worker;
    private SharedPreferences preferences;
    private ScreenView screen;
    private TextView status;
    private Button importButton;
    private Button homeButton;
    private Button settingsButton;
    private Button buzzbeeButton;
    private boolean foreground;
    private boolean guestOpen;
    private boolean busy;
    private boolean destroyed;
    private boolean running;
    private Guest activeGuest;

    private enum Guest {
        HOME("iOS 6", "/System/Library/CoreServices/SpringBoard.app/SpringBoard"),
        SETTINGS("iOS 6 Settings", "/Applications/Preferences.app/Preferences"),
        BUZZBEE("BuzzBee", null);

        final String title;
        final String executable;

        Guest(String title, String executable) {
            this.title = title;
            this.executable = executable;
        }
    }

    @Override
    public void onCreate(Bundle state) {
        super.onCreate(state);
        preferences = getSharedPreferences("portquarry", MODE_PRIVATE);
        guestThread.start();
        worker = new Handler(guestThread.getLooper());
        LinearLayout layout = new LinearLayout(this);
        layout.setBackgroundColor(0xff101923);
        layout.setOrientation(LinearLayout.VERTICAL);
        layout.setPadding(dp(16), dp(8), dp(16), dp(8));
        if (Build.VERSION.SDK_INT >= 30) {
            layout.setOnApplyWindowInsetsListener((view, windowInsets) -> {
                android.graphics.Insets bars = windowInsets.getInsets(WindowInsets.Type.systemBars()
                    | WindowInsets.Type.displayCutout());
                view.setPadding(dp(16) + bars.left, dp(8) + bars.top,
                    dp(16) + bars.right, dp(8) + bars.bottom);
                return windowInsets;
            });
        }
        TextView title = new TextView(this);
        title.setText("PortQuarry");
        title.setTextColor(0xffd4ffe9);
        title.setTextSize(28);
        layout.addView(title);

        LinearLayout controls = new LinearLayout(this);
        controls.setGravity(Gravity.CENTER_VERTICAL);
        importButton = new Button(this);
        importButton.setText("Import");
        importButton.setOnClickListener(view -> pickArchive());
        homeButton = new Button(this);
        homeButton.setText("Home");
        homeButton.setOnClickListener(view -> returnHome());
        settingsButton = new Button(this);
        settingsButton.setText("Settings");
        settingsButton.setOnClickListener(view -> openGuest(Guest.SETTINGS));
        buzzbeeButton = new Button(this);
        buzzbeeButton.setText("BuzzBee");
        buzzbeeButton.setOnClickListener(view -> openGuest(Guest.BUZZBEE));
        for (Button button : new Button[] {importButton, homeButton, settingsButton, buzzbeeButton}) {
            button.setPadding(dp(2), 0, dp(2), 0);
            controls.addView(button, new LinearLayout.LayoutParams(0, -2, 1));
        }
        layout.addView(controls);

        status = new TextView(this);
        status.setTextColor(0xffc8d5e2);
        status.setPadding(0, dp(4), 0, dp(8));
        layout.addView(status);
        screen = new ScreenView();
        layout.addView(screen, new LinearLayout.LayoutParams(-1, 0, 1));
        updateControls(firmwareRoot() == null ? "Import iPhone 4 iOS 6.0 firmware (.ipsw or archive)."
            : "iOS 6 firmware ready.");
        setContentView(layout);
    }

    @Override
    protected void onResume() {
        super.onResume();
        worker.post(() -> {
            foreground = true;
            if (guestOpen) scheduleFrame(0);
        });
    }

    @Override
    protected void onPause() {
        screen.cancelTouch();
        worker.post(() -> {
            foreground = false;
            worker.removeCallbacks(tick);
        });
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        destroyed = true;
        worker.post(() -> {
            worker.removeCallbacks(tick);
            NativeRuntime.nativeClose();
            guestThread.quitSafely();
        });
        super.onDestroy();
    }

    private void pickArchive() {
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType("*/*");
        startActivityForResult(intent, OPEN_ARCHIVE);
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request != OPEN_ARCHIVE || result != RESULT_OK || data == null || data.getData() == null) return;
        Uri uri = data.getData();
        try (Cursor details = getContentResolver().query(uri, new String[] {OpenableColumns.DISPLAY_NAME},
                null, null, null)) {
            String name = details != null && details.moveToFirst() ? details.getString(0) : uri.getLastPathSegment();
            if (name != null && name.toLowerCase(Locale.ROOT).endsWith(".ipsw")) {
                requestRootKey(uri);
                return;
            }
        } catch (SecurityException error) {
            fail("Firmware import", false, error);
            return;
        }
        importArchive(uri, null);
    }

    private void requestRootKey(Uri uri) {
        EditText key = new EditText(this);
        key.setSingleLine(true);
        key.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        AlertDialog dialog = new AlertDialog.Builder(this)
            .setTitle("iOS 6 root file system key")
            .setMessage("Enter the 72-character hexadecimal key for iPhone3,1 build 10A403.")
            .setView(key)
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Install", null)
            .create();
        dialog.setOnShowListener(ignored -> dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(view -> {
            String value = key.getText().toString().trim();
            if (!value.matches("[0-9a-fA-F]{72}")) {
                key.setError("Enter all 72 hexadecimal characters.");
                return;
            }
            dialog.dismiss();
            importArchive(uri, value);
        }));
        dialog.show();
    }

    private void importArchive(Uri uri, String key) {
        busy = true;
        updateControls("Importing and verifying firmware…");
        worker.post(() -> {
            String generation = "firmware-" + UUID.randomUUID();
            File destination = new File(getFilesDir(), generation);
            File previous = firmwareRoot();
            try (ParcelFileDescriptor archive = getContentResolver().openFileDescriptor(uri, "r")) {
                if (archive == null) throw new IOException("Unable to open the selected firmware");
                if (key == null) {
                    NativeRuntime.nativeImport(archive.getFd(), destination.getAbsolutePath());
                } else {
                    NativeRuntime.nativeInstallIpsw(archive.getFd(), key, destination.getAbsolutePath(),
                        getCacheDir().getAbsolutePath(), (stage, fraction) -> {
                            String label = stage == 0 ? "Verifying the IPSW" : stage == 1 ? "Decrypting the disk image" : "Unpacking iOS 6";
                            onUi(() -> updateControls(label + " " + (int) (fraction * 100) + "%"));
                        });
                }
                if (!preferences.edit().putString(FIRMWARE_KEY, generation).commit()) {
                    deleteTree(destination);
                    throw new IOException("Unable to select the imported firmware");
                }
                closeGuest();
                if (previous != null) deleteTree(previous);
                onUi(() -> {
                    screen.clear();
                    running = false;
                    busy = false;
                    updateControls("iOS 6 firmware ready.");
                });
            } catch (IOException | SecurityException error) {
                fail("Firmware import", false, error);
            }
        });
    }

    private File firmwareRoot() {
        String name = preferences.getString(FIRMWARE_KEY, "");
        if (!name.matches("firmware-[0-9a-f-]{36}")) return null;
        File root = new File(getFilesDir(), name);
        return root.isDirectory() ? root : null;
    }

    private static void deleteTree(File root) {
        // Never traverse archive symlinks during generation cleanup.
        try {
            android.system.StructStat info = android.system.Os.lstat(root.getAbsolutePath());
            if (android.system.OsConstants.S_ISDIR(info.st_mode)) {
                File[] children = root.listFiles();
                if (children != null) for (File child : children) deleteTree(child);
            }
            if (!root.delete()) Log.w(TAG, "Unable to remove an unused firmware entry");
        } catch (android.system.ErrnoException error) {
            if (error.errno != android.system.OsConstants.ENOENT) Log.w(TAG, "Firmware cleanup", error);
        }
    }

    private void returnHome() {
        worker.post(() -> {
            try {
                if (guestOpen && activeGuest == Guest.HOME) {
                    NativeRuntime.nativeReturnHome();
                    return;
                }
                onUi(() -> openGuest(Guest.HOME));
            } catch (IOException error) {
                closeGuest();
                fail(Guest.HOME.title, true, error);
            }
        });
    }

    private void openGuest(Guest guest) {
        File root = firmwareRoot();
        if (root == null) return;
        String name = guest.title;
        busy = true;
        screen.clear();
        updateControls("Starting " + name + "…");
        worker.post(() -> {
            closeGuest();
            try {
                String data = new File(getFilesDir(), "ios6-data").getAbsolutePath();
                if (guest == Guest.BUZZBEE) {
                    File archive = copyBuzzBee();
                    NativeRuntime.nativeOpenIpa(root.getAbsolutePath(), archive.getAbsolutePath(), getCacheDir().getAbsolutePath(), data);
                } else {
                    NativeRuntime.nativeOpen(root.getAbsolutePath(), guest.executable, data);
                }
                int[] first = NativeRuntime.nativeRender(45_000);
                if (first == null) throw new IOException("Timed out waiting for the first iOS frame");
                activeGuest = guest;
                guestOpen = true;
                onUi(() -> {
                    screen.show(first);
                    busy = false;
                    running = true;
                    updateControls(name);
                });
                scheduleFrame(0);
            } catch (IOException error) {
                closeGuest();
                fail(name, true, error);
            }
        });
    }

    private File copyBuzzBee() throws IOException {
        File archive = new File(getCacheDir(), "BuzzBee.ipa");
        try (InputStream source = getAssets().open("BuzzBee.ipa");
             FileOutputStream output = new FileOutputStream(archive)) {
            byte[] buffer = new byte[8192];
            for (int length; (length = source.read(buffer)) != -1; ) output.write(buffer, 0, length);
        }
        return archive;
    }

    private void renderNext() {
        if (!foreground || !guestOpen) return;
        try {
            int[] frame = NativeRuntime.nativeRender(20);
            if (frame != null) onUi(() -> screen.show(frame));
            scheduleFrame(activeGuest == Guest.BUZZBEE ? 0 : 16);
        } catch (IOException error) {
            closeGuest();
            fail(activeGuest.title, true, error);
        }
    }

    private void scheduleFrame(long delay) {
        worker.removeCallbacks(tick);
        if (foreground && guestOpen) worker.postDelayed(tick, delay);
    }

    private void closeGuest() {
        worker.removeCallbacks(tick);
        NativeRuntime.nativeClose();
        guestOpen = false;
    }

    private void fail(String operation, boolean guest, Exception error) {
        Log.e(TAG, operation, error);
        onUi(() -> {
            busy = false;
            if (guest) running = false;
            updateControls(operation + " failed. " + error.getMessage());
        });
    }

    private void onUi(Runnable action) {
        runOnUiThread(() -> { if (!destroyed) action.run(); });
    }

    private void updateControls(String message) {
        status.setText(message);
        importButton.setEnabled(!busy);
        settingsButton.setEnabled(!busy && firmwareRoot() != null);
        homeButton.setEnabled(settingsButton.isEnabled());
        buzzbeeButton.setEnabled(settingsButton.isEnabled());
    }

    private int dp(int value) {
        return Math.round(getResources().getDisplayMetrics().density * value);
    }

    private final class ScreenView extends View {
        private final Paint paint = new Paint(Paint.FILTER_BITMAP_FLAG);
        private final RectF bounds = new RectF();
        private Bitmap frame;
        private int pointer = -1;
        private float lastX;
        private float lastY;

        ScreenView() {
            super(MainActivity.this);
            setBackgroundColor(Color.BLACK);
            setContentDescription("iOS guest display");
        }

        void show(int[] pixels) {
            if (frame == null) frame = Bitmap.createBitmap(PIXEL_WIDTH, PIXEL_HEIGHT, Bitmap.Config.ARGB_8888);
            frame.setPixels(pixels, 0, PIXEL_WIDTH, 0, 0, PIXEL_WIDTH, PIXEL_HEIGHT);
            invalidate();
        }

        void clear() {
            cancelTouch();
            frame = null;
            invalidate();
        }

        @Override
        protected void onSizeChanged(int width, int height, int previousWidth, int previousHeight) {
            float scale = Math.min((float) width / GUEST_WIDTH, (float) height / GUEST_HEIGHT);
            float left = (width - GUEST_WIDTH * scale) / 2;
            float top = (height - GUEST_HEIGHT * scale) / 2;
            bounds.set(left, top, width - left, height - top);
        }

        @Override
        protected void onDraw(Canvas canvas) {
            super.onDraw(canvas);
            if (frame != null) canvas.drawBitmap(frame, null, bounds, paint);
        }

        @Override
        public boolean onTouchEvent(MotionEvent event) {
            int action = event.getActionMasked();
            int index = event.getActionIndex();
            if (action == MotionEvent.ACTION_DOWN) {
                if (!running || busy || !bounds.contains(event.getX(), event.getY())) return false;
                pointer = event.getPointerId(0);
                sendTouch(1, event.getX(), event.getY());
            } else if (pointer == -1) {
                return false;
            } else if (action == MotionEvent.ACTION_MOVE) {
                int active = event.findPointerIndex(pointer);
                if (active >= 0) sendTouch(2, event.getX(active), event.getY(active));
            } else if ((action == MotionEvent.ACTION_UP || action == MotionEvent.ACTION_POINTER_UP)
                && event.getPointerId(index) == pointer) {
                sendTouch(6, event.getX(index), event.getY(index));
                pointer = -1;
                performClick();
            } else if (action == MotionEvent.ACTION_CANCEL) {
                cancelTouch();
            }
            return true;
        }

        @Override
        public boolean performClick() {
            return super.performClick();
        }

        void cancelTouch() {
            if (pointer == -1) return;
            pointer = -1;
            postTouch(8, lastX, lastY);
        }

        private void sendTouch(int phase, float x, float y) {
            lastX = Math.max(0, Math.min(GUEST_WIDTH - 0.001f, (x - bounds.left) * GUEST_WIDTH / bounds.width()));
            lastY = Math.max(0, Math.min(GUEST_HEIGHT - 0.001f, (y - bounds.top) * GUEST_HEIGHT / bounds.height()));
            postTouch(phase, lastX, lastY);
        }

        private void postTouch(int phase, float x, float y) {
            worker.post(() -> {
                if (!guestOpen) return;
                NativeRuntime.nativeTouch(phase, x, y);
                scheduleFrame(0);
            });
        }
    }
}
