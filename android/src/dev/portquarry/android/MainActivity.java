package dev.portquarry.android;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.res.ColorStateList;
import android.database.Cursor;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.RectF;
import android.graphics.Typeface;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.graphics.drawable.StateListDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.ParcelFileDescriptor;
import android.provider.OpenableColumns;
import android.text.InputType;
import android.text.TextUtils;
import android.util.Log;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.view.WindowInsets;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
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
    private static final int BACKGROUND = 0xff0c111a;
    private static final int SURFACE = 0xff131c29;
    private static final int SCREEN = 0xff080c13;
    private static final int EDGE = 0xff29394d;
    private static final int TEXT = 0xffeff4fb;
    private static final int MUTED = 0xffa6b5c7;
    private static final int ACCENT = 0xffb1cbff;
    private static final int SELECTED = 0xff223b61;
    private static final int ERROR = 0xffffb7b0;

    private final HandlerThread guestThread = new HandlerThread("PortQuarry guest");
    private final Runnable tick = this::renderNext;
    private Handler worker;
    private SharedPreferences preferences;
    private ScreenView screen;
    private FrameLayout stage;
    private LinearLayout placeholder;
    private TextView placeholderTitle;
    private TextView placeholderDetails;
    private Button placeholderAction;
    private ProgressBar progress;
    private TextView status;
    private View statusIndicator;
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
    private Guest selectedGuest;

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
        layout.setBackgroundColor(BACKGROUND);
        layout.setOrientation(LinearLayout.VERTICAL);
        layout.setPadding(dp(14), dp(6), dp(14), dp(8));
        if (Build.VERSION.SDK_INT >= 30) {
            layout.setOnApplyWindowInsetsListener((view, windowInsets) -> {
                android.graphics.Insets bars = windowInsets.getInsets(WindowInsets.Type.systemBars()
                    | WindowInsets.Type.displayCutout());
                view.setPadding(dp(14) + bars.left, dp(6) + bars.top,
                    dp(14) + bars.right, dp(8) + bars.bottom);
                return windowInsets;
            });
        }
        LinearLayout toolbar = new LinearLayout(this);
        toolbar.setGravity(Gravity.CENTER_VERTICAL);
        TextView title = text(24, TEXT, true);
        title.setText("PortQuarry");
        if (Build.VERSION.SDK_INT >= 28) title.setAccessibilityHeading(true);
        toolbar.addView(title, new LinearLayout.LayoutParams(0, -2, 1));
        importButton = action("Import", QuarryIcon.Shape.FOLDER, false, view -> pickArchive());
        importButton.setContentDescription("Import firmware");
        toolbar.addView(importButton, new LinearLayout.LayoutParams(-2, dp(46)));
        layout.addView(toolbar, new LinearLayout.LayoutParams(-1, dp(52)));

        LinearLayout current = new LinearLayout(this);
        current.setGravity(Gravity.CENTER_VERTICAL);
        current.setPadding(dp(10), dp(4), dp(10), dp(4));
        current.setMinimumHeight(dp(34));
        current.setBackground(surface(SURFACE, 10, 0));
        statusIndicator = new View(this);
        LinearLayout.LayoutParams indicatorPosition = new LinearLayout.LayoutParams(dp(6), dp(6));
        indicatorPosition.rightMargin = dp(8);
        current.addView(statusIndicator, indicatorPosition);
        status = text(12, MUTED, true);
        status.setMaxLines(2);
        status.setEllipsize(TextUtils.TruncateAt.END);
        status.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        current.addView(status, new LinearLayout.LayoutParams(0, -2, 1));
        LinearLayout.LayoutParams statusPosition = new LinearLayout.LayoutParams(-1, -2);
        statusPosition.topMargin = dp(3);
        statusPosition.bottomMargin = dp(8);
        layout.addView(current, statusPosition);

        stage = new FrameLayout(this);
        stage.setBackground(surface(SURFACE, 16, EDGE));
        stage.setClipToOutline(true);
        stage.setPadding(dp(4), dp(4), dp(4), dp(4));
        screen = new ScreenView();
        stage.addView(screen, new FrameLayout.LayoutParams(-1, -1));
        stage.addView(makePlaceholder(), new FrameLayout.LayoutParams(-1, -2, Gravity.CENTER));
        layout.addView(stage, new LinearLayout.LayoutParams(-1, 0, 1));

        LinearLayout controls = new LinearLayout(this);
        controls.setGravity(Gravity.CENTER_VERTICAL);
        controls.setPadding(dp(4), dp(4), dp(4), dp(4));
        controls.setBackground(surface(SURFACE, 15, EDGE));
        homeButton = action("Home", QuarryIcon.Shape.HOME, true, view -> returnHome());
        settingsButton = action("Settings", QuarryIcon.Shape.SETTINGS, true, view -> openGuest(Guest.SETTINGS));
        buzzbeeButton = action("BuzzBee", QuarryIcon.Shape.GAME, true, view -> openGuest(Guest.BUZZBEE));
        for (Button button : new Button[] {homeButton, settingsButton, buzzbeeButton}) {
            LinearLayout.LayoutParams position = new LinearLayout.LayoutParams(0, dp(50), 1);
            position.leftMargin = dp(2);
            position.rightMargin = dp(2);
            controls.addView(button, position);
        }
        LinearLayout.LayoutParams controlsPosition = new LinearLayout.LayoutParams(-1, -2);
        controlsPosition.topMargin = dp(9);
        layout.addView(controls, controlsPosition);

        updateControls(firmwareRoot() == null ? "Firmware required" : "iPhone 4 · iOS 6.0");
        setContentView(layout);
        worker.post(this::pruneUnusedFirmware);
    }

    private LinearLayout makePlaceholder() {
        placeholder = new LinearLayout(this);
        placeholder.setOrientation(LinearLayout.VERTICAL);
        placeholder.setGravity(Gravity.CENTER_HORIZONTAL);
        placeholder.setPadding(dp(24), dp(10), dp(24), dp(10));
        View device = new View(this);
        device.setBackground(icon(QuarryIcon.Shape.DEVICE, ACCENT, 36));
        placeholder.addView(device, new LinearLayout.LayoutParams(dp(36), dp(36)));

        placeholderTitle = text(22, TEXT, true);
        placeholderTitle.setGravity(Gravity.CENTER);
        LinearLayout.LayoutParams titlePosition = new LinearLayout.LayoutParams(-1, -2);
        titlePosition.topMargin = dp(12);
        placeholder.addView(placeholderTitle, titlePosition);

        placeholderDetails = text(14, MUTED, false);
        placeholderDetails.setGravity(Gravity.CENTER);
        placeholderDetails.setLineSpacing(dp(3), 1f);
        LinearLayout.LayoutParams detailsPosition = new LinearLayout.LayoutParams(-1, -2);
        detailsPosition.topMargin = dp(6);
        placeholder.addView(placeholderDetails, detailsPosition);

        placeholderAction = action("Import firmware", null, false, view -> {
            if (firmwareRoot() == null) pickArchive();
            else openGuest(Guest.HOME);
        });
        placeholderAction.setSelected(true);
        placeholderAction.setPadding(dp(20), 0, dp(20), 0);
        LinearLayout.LayoutParams buttonPosition = new LinearLayout.LayoutParams(-2, dp(48));
        buttonPosition.topMargin = dp(18);
        placeholder.addView(placeholderAction, buttonPosition);

        progress = new ProgressBar(this);
        progress.setIndeterminateTintList(ColorStateList.valueOf(ACCENT));
        LinearLayout.LayoutParams progressPosition = new LinearLayout.LayoutParams(dp(30), dp(30));
        progressPosition.topMargin = dp(15);
        placeholder.addView(progress, progressPosition);
        return placeholder;
    }

    private TextView text(float size, int color, boolean medium) {
        TextView view = new TextView(this);
        view.setTextSize(size);
        view.setTextColor(color);
        view.setFontFeatureSettings("kern");
        if (medium) view.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        return view;
    }

    private Button action(String title, QuarryIcon.Shape shape, boolean stacked, View.OnClickListener click) {
        Button button = new Button(this);
        button.setText(title);
        button.setAllCaps(false);
        button.setTextSize(stacked ? 12 : 13);
        button.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        button.setGravity(Gravity.CENTER);
        button.setMinWidth(0);
        button.setMinimumWidth(0);
        button.setMinHeight(0);
        button.setMinimumHeight(0);
        button.setPadding(dp(stacked ? 3 : 10), dp(stacked ? 5 : 0), dp(stacked ? 3 : 10), dp(stacked ? 4 : 0));
        button.setStateListAnimator(null);
        button.setTextColor(new ColorStateList(new int[][] {
            {-android.R.attr.state_enabled}, {android.R.attr.state_selected}, {}
        }, new int[] {0xff718095, ACCENT, TEXT}));
        StateListDrawable panel = new StateListDrawable();
        panel.addState(new int[] {android.R.attr.state_selected}, surface(SELECTED, 10, 0));
        panel.addState(new int[] {}, surface(stacked ? Color.TRANSPARENT : SURFACE, 10, stacked ? 0 : EDGE));
        button.setBackground(new RippleDrawable(ColorStateList.valueOf(0x3f9fc2ff), panel, surface(Color.WHITE, 10, 0)));
        if (shape != null) {
            Drawable glyph = icon(shape, ACCENT, stacked ? 19 : 16);
            button.setCompoundDrawablePadding(dp(stacked ? 3 : 6));
            if (stacked) button.setCompoundDrawables(null, glyph, null, null);
            else button.setCompoundDrawablesRelative(glyph, null, null, null);
        }
        button.setOnClickListener(click);
        return button;
    }

    private QuarryIcon icon(QuarryIcon.Shape shape, int color, int size) {
        QuarryIcon icon = new QuarryIcon(shape, color);
        icon.setBounds(0, 0, dp(size), dp(size));
        return icon;
    }

    private GradientDrawable surface(int fill, int radius, int stroke) {
        GradientDrawable drawable = new GradientDrawable();
        drawable.setColor(fill);
        drawable.setCornerRadius(dp(radius));
        if (stroke != 0) drawable.setStroke(dp(1), stroke);
        return drawable;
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
                    selectedGuest = null;
                    updateControls("iPhone 4 · iOS 6.0");
                });
            } catch (IOException | SecurityException error) {
                if (!generation.equals(preferences.getString(FIRMWARE_KEY, ""))) deleteTree(destination);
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

    private void pruneUnusedFirmware() {
        File selected = firmwareRoot();
        File[] obsolete = getFilesDir().listFiles(file -> selected != null
            && file.getName().matches("firmware-[0-9a-f-]{36}") && !file.getName().equals(selected.getName()));
        if (obsolete != null) for (File generation : obsolete) deleteTree(generation);
        long staleSince = System.currentTimeMillis() - 24 * 60 * 60 * 1000;
        pruneStaging(getFilesDir(), staleSince, "\\.firmware-[A-Za-z0-9]+|\\.portquarry-ipsw-[A-Za-z0-9]+");
        pruneStaging(getCacheDir(), staleSince, "portquarry-app-[A-Za-z0-9]+");
    }

    private static void pruneStaging(File root, long staleSince, String names) {
        File[] abandoned = root.listFiles(file -> file.getName().matches(names) && file.lastModified() < staleSince);
        if (abandoned != null) for (File staging : abandoned) deleteTree(staging);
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
        selectedGuest = guest;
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
            if (guest) {
                running = false;
                selectedGuest = null;
            }
            updateControls(operation + " failed. " + error.getMessage(), true);
        });
    }

    private void onUi(Runnable action) {
        runOnUiThread(() -> { if (!destroyed) action.run(); });
    }

    private void updateControls(String message) {
        updateControls(message, false);
    }

    private void updateControls(String message, boolean failed) {
        boolean ready = firmwareRoot() != null;
        status.setText(message);
        status.setTextColor(failed ? ERROR : MUTED);
        statusIndicator.setBackground(surface(failed ? ERROR : busy ? ACCENT : ready ? 0xff89d8bd : MUTED, 8, 0));
        importButton.setVisibility(ready ? View.VISIBLE : View.GONE);
        importButton.setEnabled(!busy);
        for (Button button : new Button[] {homeButton, settingsButton, buzzbeeButton}) {
            button.setEnabled(!busy && ready);
            button.setAlpha(ready ? 1f : 0.6f);
        }
        homeButton.setSelected(selectedGuest == Guest.HOME);
        settingsButton.setSelected(selectedGuest == Guest.SETTINGS);
        buzzbeeButton.setSelected(selectedGuest == Guest.BUZZBEE);
        placeholderTitle.setText(busy ? (selectedGuest == null ? "Installing firmware" : "Starting " + selectedGuest.title)
            : ready ? "iOS 6 is ready" : "Set up iOS 6");
        placeholderDetails.setText("Import an iPhone 4 IPSW or a PortQuarry firmware archive.");
        placeholderDetails.setVisibility(!busy && !ready ? View.VISIBLE : View.GONE);
        placeholderAction.setText(ready ? "Open iOS 6" : "Import firmware");
        placeholderAction.setVisibility(busy ? View.GONE : View.VISIBLE);
        progress.setVisibility(busy ? View.VISIBLE : View.GONE);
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
            setContentDescription("iOS guest display");
            setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        }

        void show(int[] pixels) {
            if (frame == null) {
                frame = Bitmap.createBitmap(PIXEL_WIDTH, PIXEL_HEIGHT, Bitmap.Config.ARGB_8888);
                placeholder.setVisibility(View.GONE);
                stage.setBackground(surface(SCREEN, 16, EDGE));
                setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_YES);
            }
            frame.setPixels(pixels, 0, PIXEL_WIDTH, 0, 0, PIXEL_WIDTH, PIXEL_HEIGHT);
            invalidate();
        }

        void clear() {
            cancelTouch();
            frame = null;
            placeholder.setVisibility(View.VISIBLE);
            stage.setBackground(surface(SURFACE, 16, EDGE));
            setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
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
