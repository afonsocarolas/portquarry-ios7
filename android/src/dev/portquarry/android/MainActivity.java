package dev.portquarry.android;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.res.ColorStateList;
import android.database.Cursor;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.RectF;
import android.graphics.Typeface;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.InsetDrawable;
import android.graphics.drawable.LayerDrawable;
import android.graphics.drawable.RippleDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.ParcelFileDescriptor;
import android.os.SystemClock;
import android.provider.OpenableColumns;
import android.text.InputType;
import android.util.Log;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.ImageButton;
import android.widget.ImageView;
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
    private static final int BACKGROUND = 0xff08090c;
    private static final int SURFACE = 0xff1c1f25;
    private static final int SCREEN = 0xff07080a;
    private static final int EDGE = 0xff41454e;
    private static final int TEXT = 0xffeff4fb;
    private static final int MUTED = 0xffa6b5c7;
    private static final int ACCENT = 0xffb1cbff;
    private static final int ERROR = 0xffffb7b0;
    private static final int TOP_BEZEL = 48;
    private static final int BOTTOM_BEZEL = 70;

    private final HandlerThread guestThread = new HandlerThread("PortQuarry guest");
    private final Runnable tick = this::renderNext;
    private Handler worker;
    private CameraFeed camera;
    private SharedPreferences preferences;
    private ScreenView screen;
    private LinearLayout placeholder;
    private TextView placeholderTitle;
    private TextView placeholderDetails;
    private Button placeholderAction;
    private ProgressBar progress;
    private ImageButton homeButton;
    private ImageButton settingsButton;
    private boolean foreground;
    private boolean guestOpen;
    private boolean busy;
    private boolean destroyed;
    private boolean running;

    @Override
    public void onCreate(Bundle state) {
        super.onCreate(state);
        preferences = getSharedPreferences("portquarry", MODE_PRIVATE);
        guestThread.start();
        worker = new Handler(guestThread.getLooper());
        camera = new CameraFeed(this, worker);
        FrameLayout layout = new FrameLayout(this);
        layout.setBackgroundColor(BACKGROUND);
        layout.setPadding(dp(10), dp(8), dp(10), dp(8));
        if (Build.VERSION.SDK_INT >= 30) {
            layout.setOnApplyWindowInsetsListener((view, windowInsets) -> {
                android.graphics.Insets bars = windowInsets.getInsets(WindowInsets.Type.systemBars()
                    | WindowInsets.Type.displayCutout());
                view.setPadding(dp(10) + bars.left, dp(8) + bars.top,
                    dp(10) + bars.right, dp(8) + bars.bottom);
                return windowInsets;
            });
        } else {
            getWindow().addFlags(WindowManager.LayoutParams.FLAG_FULLSCREEN);
        }
        layout.addView(makePhone(), new FrameLayout.LayoutParams(-2, -2, Gravity.CENTER));
        setContentView(layout);
        if (Build.VERSION.SDK_INT >= 30 && getWindow().getInsetsController() != null) {
            getWindow().getInsetsController().hide(WindowInsets.Type.statusBars());
        }
        updateControls("");
        worker.post(this::pruneUnusedFirmware);
        if (firmwareRoot() != null) openHome();
    }

    private LinearLayout makePhone() {
        LinearLayout phone = new PhoneLayout();
        phone.setOrientation(LinearLayout.VERTICAL);
        GradientDrawable rim = gradient(GradientDrawable.Orientation.TL_BR, 25,
            0xffcbd0d8, 0xff4c5059, 0xff8e959e);
        GradientDrawable glass = gradient(GradientDrawable.Orientation.TOP_BOTTOM, 23,
            0xff222329, 0xff090a0d, 0xff16171b);
        LayerDrawable shell = new LayerDrawable(new Drawable[] {rim, glass});
        shell.setLayerInset(1, dp(2), dp(2), dp(2), dp(2));
        phone.setBackground(shell);
        phone.setPadding(dp(11), dp(3), dp(11), dp(3));
        phone.setElevation(dp(10));

        FrameLayout bezel = new FrameLayout(this);
        View speaker = new View(this);
        speaker.setBackground(surface(0xff08090b, 3, 0xff373940));
        bezel.addView(speaker, new FrameLayout.LayoutParams(dp(46), dp(5), Gravity.CENTER));
        View camera = new View(this);
        camera.setBackground(surface(0xff202933, 4, 0xff363c46));
        camera.setTranslationX(-dp(41));
        bezel.addView(camera, new FrameLayout.LayoutParams(dp(6), dp(6), Gravity.CENTER));
        settingsButton = iconButton("PortQuarry settings", QuarryIcon.Shape.SETTINGS, 11,
            surface(0xff24262c, 10, 0xff34363f), view -> showSettings());
        bezel.addView(settingsButton, new FrameLayout.LayoutParams(dp(44), dp(44), Gravity.END | Gravity.CENTER_VERTICAL));
        phone.addView(bezel, new LinearLayout.LayoutParams(-1, dp(TOP_BEZEL)));

        FrameLayout stage = new FrameLayout(this);
        stage.setBackgroundColor(SCREEN);
        screen = new ScreenView();
        stage.addView(screen, new FrameLayout.LayoutParams(-1, -1));
        stage.addView(makePlaceholder(), new FrameLayout.LayoutParams(-1, -1));
        phone.addView(stage, new LinearLayout.LayoutParams(-1, 0, 1));

        FrameLayout chin = new FrameLayout(this);
        GradientDrawable round = gradient(GradientDrawable.Orientation.TOP_BOTTOM, 28,
            0xff07080a, 0xff252831);
        round.setStroke(dp(1), 0xff474b55);
        homeButton = iconButton("Home", QuarryIcon.Shape.HOME, 15, round, view -> returnHome());
        chin.addView(homeButton, new FrameLayout.LayoutParams(dp(54), dp(54), Gravity.CENTER));
        phone.addView(chin, new LinearLayout.LayoutParams(-1, dp(BOTTOM_BEZEL)));
        return phone;
    }

    private LinearLayout makePlaceholder() {
        placeholder = new LinearLayout(this);
        placeholder.setOrientation(LinearLayout.VERTICAL);
        placeholder.setGravity(Gravity.CENTER);
        placeholder.setBackgroundColor(SCREEN);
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
        placeholderDetails.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        LinearLayout.LayoutParams detailsPosition = new LinearLayout.LayoutParams(-1, -2);
        detailsPosition.topMargin = dp(6);
        placeholder.addView(placeholderDetails, detailsPosition);

        placeholderAction = action("Import firmware", QuarryIcon.Shape.FOLDER, view -> {
            if (firmwareRoot() == null) pickArchive();
            else openHome();
        });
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

    private Button action(String title, QuarryIcon.Shape shape, View.OnClickListener click) {
        Button button = new Button(this);
        button.setText(title);
        button.setAllCaps(false);
        button.setTextSize(14);
        button.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        button.setGravity(Gravity.CENTER);
        button.setMinWidth(0);
        button.setMinimumWidth(0);
        button.setMinHeight(0);
        button.setMinimumHeight(0);
        button.setPadding(dp(12), 0, dp(12), 0);
        button.setStateListAnimator(null);
        button.setTextColor(TEXT);
        button.setBackground(new RippleDrawable(ColorStateList.valueOf(0x3fb4c8e7), surface(SURFACE, 10, EDGE), null));
        if (shape != null) {
            button.setCompoundDrawablePadding(dp(8));
            button.setCompoundDrawablesRelative(icon(shape, ACCENT, 16), null, null, null);
        }
        button.setOnClickListener(click);
        return button;
    }

    private ImageButton iconButton(String description, QuarryIcon.Shape shape, int padding,
            Drawable background, View.OnClickListener click) {
        ImageButton button = new ImageButton(this);
        button.setContentDescription(description);
        button.setImageDrawable(new QuarryIcon(shape, 0xffd1d5dd));
        button.setScaleType(ImageView.ScaleType.FIT_CENTER);
        button.setBackground(new RippleDrawable(ColorStateList.valueOf(0x448d99ae), background, null));
        button.setPadding(dp(padding), dp(padding), dp(padding), dp(padding));
        button.setOnClickListener(click);
        return button;
    }

    private QuarryIcon icon(QuarryIcon.Shape shape, int color, int size) {
        QuarryIcon icon = new QuarryIcon(shape, color);
        icon.setBounds(0, 0, dp(size), dp(size));
        return icon;
    }

    private GradientDrawable gradient(GradientDrawable.Orientation direction, int radius, int... colors) {
        GradientDrawable drawable = new GradientDrawable(direction, colors);
        drawable.setCornerRadius(dp(radius));
        return drawable;
    }

    private GradientDrawable surface(int fill, int radius, int stroke) {
        GradientDrawable drawable = new GradientDrawable();
        drawable.setColor(fill);
        drawable.setCornerRadius(dp(radius));
        if (stroke != 0) drawable.setStroke(dp(1), stroke);
        return drawable;
    }

    private void showSettings() {
        if (busy) return;
        screen.cancelTouch();
        boolean ready = firmwareRoot() != null;
        LinearLayout panel = new LinearLayout(this);
        panel.setOrientation(LinearLayout.VERTICAL);
        panel.setPadding(dp(22), dp(8), dp(22), dp(6));
        TextView firmware = text(15, TEXT, true);
        firmware.setText("Firmware");
        panel.addView(firmware);
        TextView version = text(13, MUTED, false);
        version.setText(ready ? "iPhone 4 · iOS 6.0" : "No firmware installed");
        LinearLayout.LayoutParams versionPosition = new LinearLayout.LayoutParams(-1, -2);
        versionPosition.topMargin = dp(3);
        panel.addView(version, versionPosition);

        AlertDialog dialog = new AlertDialog.Builder(this)
            .setTitle("PortQuarry Settings")
            .setView(panel)
            .setPositiveButton("Done", null)
            .create();
        Button importFirmware = action(ready ? "Replace firmware…" : "Import firmware…",
            QuarryIcon.Shape.FOLDER, view -> {
                dialog.dismiss();
                pickArchive();
            });
        LinearLayout.LayoutParams importPosition = new LinearLayout.LayoutParams(-1, dp(48));
        importPosition.topMargin = dp(14);
        panel.addView(importFirmware, importPosition);
        if (ready) {
            Button restart = action("Restart iOS 6", null, view -> {
                dialog.dismiss();
                openHome();
            });
            LinearLayout.LayoutParams restartPosition = new LinearLayout.LayoutParams(-1, dp(48));
            restartPosition.topMargin = dp(8);
            panel.addView(restart, restartPosition);
        }
        dialog.show();
        if (dialog.getWindow() != null) {
            dialog.getWindow().setBackgroundDrawable(new InsetDrawable(surface(SURFACE, 18, EDGE), dp(10)));
        }
        Button done = dialog.getButton(AlertDialog.BUTTON_POSITIVE);
        done.setAllCaps(false);
        done.setTextColor(ACCENT);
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
            camera.stop();
        });
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        destroyed = true;
        worker.post(() -> {
            closeGuest();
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
                    openHome();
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
        pruneStaging(getCacheDir(), staleSince,
            "portquarry-app-[A-Za-z0-9]+|portquarry-buzzbee-[0-9]+\\.ipa|BuzzBee\\.ipa");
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
        if (busy) return;
        if (!running) {
            openHome();
            return;
        }
        worker.post(() -> {
            try {
                if (guestOpen) NativeRuntime.nativeReturnHome();
            } catch (IOException error) {
                closeGuest();
                fail("Home", true, error);
            }
        });
    }

    private void openHome() {
        File root = firmwareRoot();
        if (root == null || busy) return;
        busy = true;
        running = false;
        screen.clear();
        updateControls("Starting iOS 6…");
        worker.post(() -> {
            closeGuest();
            try {
                String data = new File(getFilesDir(), "ios6-data").getAbsolutePath();
                File archive = File.createTempFile("portquarry-buzzbee-", ".ipa", getCacheDir());
                try {
                    copyBuzzBee(archive);
                    NativeRuntime.nativeOpenHome(root.getAbsolutePath(), archive.getAbsolutePath(),
                        getCacheDir().getAbsolutePath(), data);
                } finally {
                    if (!archive.delete()) Log.w(TAG, "Unable to remove the temporary BuzzBee archive");
                }
                int[] first = NativeRuntime.nativeRender(45_000);
                if (first == null) throw new IOException("Timed out waiting for the first iOS frame");
                guestOpen = true;
                onUi(() -> {
                    screen.show(first);
                    busy = false;
                    running = true;
                    updateControls("");
                });
                scheduleFrame(0);
            } catch (IOException error) {
                closeGuest();
                fail("iOS 6", true, error);
            }
        });
    }

    private void copyBuzzBee(File archive) throws IOException {
        try (InputStream source = getAssets().open("BuzzBee.ipa");
             FileOutputStream output = new FileOutputStream(archive)) {
            byte[] buffer = new byte[8192];
            for (int length; (length = source.read(buffer)) != -1; ) output.write(buffer, 0, length);
        }
    }

    private void renderNext() {
        if (!foreground || !guestOpen) return;
        long started = SystemClock.uptimeMillis();
        try {
            int[] frame = NativeRuntime.nativeRender(20);
            camera.update(NativeRuntime.nativeWantsCamera());
            if (frame != null) onUi(() -> screen.show(frame));
            scheduleFrame(frame == null ? 0 : Math.max(0, 16 - (SystemClock.uptimeMillis() - started)));
        } catch (IOException error) {
            closeGuest();
            fail("iOS 6", true, error);
        }
    }

    private void scheduleFrame(long delay) {
        worker.removeCallbacks(tick);
        if (foreground && guestOpen) worker.postDelayed(tick, delay);
    }

    private void closeGuest() {
        worker.removeCallbacks(tick);
        camera.stop();
        NativeRuntime.nativeClose();
        guestOpen = false;
    }

    private void fail(String operation, boolean guest, Exception error) {
        Log.e(TAG, operation, error);
        onUi(() -> {
            busy = false;
            String message = operation + " failed. " + error.getMessage();
            if (guest) {
                running = false;
                screen.clear();
            } else if (running) {
                new AlertDialog.Builder(this).setTitle(operation).setMessage(error.getMessage())
                    .setPositiveButton("OK", null).show();
            }
            updateControls(message, true);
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
        settingsButton.setEnabled(!busy);
        settingsButton.setAlpha(busy ? 0.45f : 1f);
        homeButton.setEnabled(!busy && ready);
        homeButton.setAlpha(!busy && ready ? 1f : 0.55f);
        placeholder.setVisibility(!running || busy ? View.VISIBLE : View.GONE);
        placeholderTitle.setText(ready || busy ? "iOS 6" : "Set up iOS 6");
        placeholderDetails.setTextColor(failed ? ERROR : MUTED);
        placeholderDetails.setText(busy || failed ? message
            : ready ? "iPhone 4" : "Import an iPhone 4 IPSW or a PortQuarry firmware archive.");
        placeholderAction.setText(ready ? "Open iOS 6" : "Import firmware");
        placeholderAction.setVisibility(busy ? View.GONE : View.VISIBLE);
        progress.setVisibility(busy ? View.VISIBLE : View.GONE);
    }

    private int dp(int value) {
        return Math.round(getResources().getDisplayMetrics().density * value);
    }

    private final class PhoneLayout extends LinearLayout {
        PhoneLayout() {
            super(MainActivity.this);
        }

        @Override
        protected void onMeasure(int widthSpec, int heightSpec) {
            int horizontal = getPaddingLeft() + getPaddingRight();
            int vertical = getPaddingTop() + getPaddingBottom() + dp(TOP_BEZEL) + dp(BOTTOM_BEZEL);
            int width = Math.min(MeasureSpec.getSize(widthSpec), dp(460)) - horizontal;
            int height = MeasureSpec.getSize(heightSpec) - vertical;
            int displayWidth = Math.max(0, Math.min(width, height * GUEST_WIDTH / GUEST_HEIGHT));
            int displayHeight = displayWidth * GUEST_HEIGHT / GUEST_WIDTH;
            super.onMeasure(MeasureSpec.makeMeasureSpec(horizontal + displayWidth, MeasureSpec.EXACTLY),
                MeasureSpec.makeMeasureSpec(vertical + displayHeight, MeasureSpec.EXACTLY));
        }
    }

    private final class ScreenView extends View {
        private final Paint paint = new Paint(Paint.FILTER_BITMAP_FLAG);
        private final RectF bounds = new RectF();
        private final Runnable moveFrame = this::flushMove;
        private Bitmap frame;
        private int pointer = -1;
        private boolean movePending;
        private float lastX;
        private float lastY;
        private long lastEventTime;

        ScreenView() {
            super(MainActivity.this);
            setContentDescription("iOS guest display");
            setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        }

        void show(int[] pixels) {
            if (frame == null) {
                frame = Bitmap.createBitmap(PIXEL_WIDTH, PIXEL_HEIGHT, Bitmap.Config.ARGB_8888);
                setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_YES);
            }
            frame.setPixels(pixels, 0, PIXEL_WIDTH, 0, 0, PIXEL_WIDTH, PIXEL_HEIGHT);
            invalidate();
        }

        void clear() {
            cancelTouch();
            frame = null;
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
                sendTouch(1, event.getX(), event.getY(), event.getEventTime());
            } else if (pointer == -1) {
                return false;
            } else if (action == MotionEvent.ACTION_MOVE) {
                int active = event.findPointerIndex(pointer);
                if (active >= 0) {
                    updateTouch(event.getX(active), event.getY(active), event.getEventTime());
                    if (!movePending) {
                        movePending = true;
                        postOnAnimation(moveFrame);
                    }
                }
            } else if ((action == MotionEvent.ACTION_UP || action == MotionEvent.ACTION_POINTER_UP)
                && event.getPointerId(index) == pointer) {
                flushMove();
                sendTouch(6, event.getX(index), event.getY(index), event.getEventTime());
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
            removeCallbacks(moveFrame);
            movePending = false;
            pointer = -1;
            postTouch(8, lastX, lastY, SystemClock.uptimeMillis());
        }

        private void flushMove() {
            if (!movePending) return;
            movePending = false;
            removeCallbacks(moveFrame);
            postTouch(2, lastX, lastY, lastEventTime);
        }

        private void sendTouch(int phase, float x, float y, long time) {
            updateTouch(x, y, time);
            postTouch(phase, lastX, lastY, time);
        }

        private void updateTouch(float x, float y, long time) {
            lastX = Math.max(0, Math.min(GUEST_WIDTH - 0.001f, (x - bounds.left) * GUEST_WIDTH / bounds.width()));
            lastY = Math.max(0, Math.min(GUEST_HEIGHT - 0.001f, (y - bounds.top) * GUEST_HEIGHT / bounds.height()));
            lastEventTime = time;
        }

        private void postTouch(int phase, float x, float y, long time) {
            worker.post(() -> {
                if (!guestOpen) return;
                NativeRuntime.nativeTouch(phase, x, y, Math.max(0, SystemClock.uptimeMillis() - time));
            });
        }
    }
}
