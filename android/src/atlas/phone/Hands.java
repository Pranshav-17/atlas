package atlas.phone;

import android.accessibilityservice.AccessibilityService;
import android.accessibilityservice.GestureDescription;
import android.app.AlarmManager;
import android.app.DownloadManager;
import android.app.KeyguardManager;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.ComponentName;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.database.Cursor;
import android.graphics.Bitmap;
import android.graphics.Path;
import android.graphics.Point;
import android.graphics.Rect;
import android.hardware.camera2.CameraCharacteristics;
import android.hardware.camera2.CameraManager;
import android.hardware.display.DisplayManager;
import android.media.AudioAttributes;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioTrack;
import android.media.MediaPlayer;
import android.media.RingtoneManager;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.Uri;
import android.os.BatteryManager;
import android.os.Bundle;
import android.os.PowerManager;
import android.provider.AlarmClock;
import android.provider.ContactsContract;
import android.provider.MediaStore;
import android.provider.Settings;
import android.speech.tts.TextToSpeech;
import android.speech.tts.UtteranceProgressListener;
import android.text.format.DateFormat;
import android.util.Base64;
import android.util.Log;
import android.view.Display;
import android.view.KeyEvent;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.accessibility.AccessibilityWindowInfo;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.util.ArrayList;
import java.util.Calendar;
import java.util.Date;
import java.util.Iterator;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import java.util.regex.Pattern;
import java.util.stream.Collectors;

/** ATLAS's hands on the phone: asks the laptop what to do, does it, and says how it went. */
public class Hands extends AccessibilityService {
    static volatile Hands self;

    /** Payments, passwords and Secure Folder: he never opens these, and switches himself off when the user does. */
    static final Pattern PRIVATE = Pattern.compile("(?i)paisa|phonepe|paytm|\\bbhim|\\bupi|upi\\b|bank|wallet|samsung\\.android\\.spay|\\bsbi|yono|hdfc|icici|axis|kotak|\\bcred\\b|dreamplug|paypal|"
            + "razorpay|binance|coin(?:base|dcx|switch)|zerodha|\\bkite|groww|upstox|angelone|angelmobile|indwealth|wazirx|mobikwik|freecharge|myairtelapp|venmo|squareup\\.cash|revolut|transferwise|"
            + "authenticator|authy|bitwarden|passw|lastpass|dashlane|keepass|keeper|enpass|nordpass|proton\\.android\\.pass|samsungpass|roboform|duosecurity|\\baegis|digilocker|credentialmanager|knox|securefolder");
    /** Screens for a password or the phone's own lock code, inside other apps. */
    private static final Pattern SECRET = Pattern.compile("(?i)passw|passkey|credential|(?:confirm|choose)lock");
    /** Apps he neither sees nor touches: those, and Android's own "allow this?" questions. */
    static final Pattern BARRED = Pattern.compile(PRIVATE + "|packageinstaller|permissioncontroller|^atlas\\.phone$");
    private static final Set<String> MAY_START = Set.of(Intent.ACTION_VIEW, Intent.ACTION_SENDTO, Intent.ACTION_CALL, Intent.ACTION_WEB_SEARCH, "android.intent.action.SET_ALARM",
            "android.intent.action.SET_TIMER", "android.intent.action.SHOW_ALARMS", "android.media.action.STILL_IMAGE_CAMERA", "android.media.action.MEDIA_PLAY_FROM_SEARCH");
    private static final Map<String, Integer> KEYS = Map.of("back", GLOBAL_ACTION_BACK, "home", GLOBAL_ACTION_HOME, "recents", GLOBAL_ACTION_RECENTS, "notifications", GLOBAL_ACTION_NOTIFICATIONS,
            "quick", GLOBAL_ACTION_QUICK_SETTINGS, "lock", GLOBAL_ACTION_LOCK_SCREEN);

    private static final String NO_NOTES = "notifications aren't allowed yet; open the ATLAS app and allow them";

    private final Object bell = new Object();
    private volatile boolean alive;
    volatile boolean there;  // the laptop answered the last time
    private MediaPlayer ringing;
    private TextToSpeech voice;
    private volatile Set<String> icons = Set.of();  // what the icons of the private apps are called
    private final ExecutorService mouth = Executors.newSingleThreadExecutor();
    private volatile int turn;  // of the talk: what was still to be said before it is dropped
    private static JSONObject done = new JSONObject();  // how the last thing went, until the laptop knows; it stays when he's switched off and on

    // -- the line to the laptop ------------------------------------------------------------

    @Override
    protected void onServiceConnected() {
        self = this;
        alive = true;
        voice = new TextToSpeech(this, ok -> { });
        why = "";
        sign(this, true, READY);
        Toast.makeText(getApplicationContext(), "ATLAS accessibility: On", Toast.LENGTH_SHORT).show();
        PackageManager pm = getPackageManager();
        icons = pm.queryIntentActivities(new Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER), 0).stream()
                .filter(a -> PRIVATE.matcher(a.activityInfo.packageName).find()).map(a -> a.loadLabel(pm).toString()).collect(Collectors.toSet());
        voice.setOnUtteranceProgressListener(new UtteranceProgressListener() {
            @Override public void onStart(String id) { }
            @Override public void onError(String id) { }
            @Override public void onDone(String id) {
                if (id.equals("ask")) listen();
            }
        });
        getSystemService(ConnectivityManager.class).registerDefaultNetworkCallback(network);
        registerReceiver(screen, new IntentFilter(Intent.ACTION_SCREEN_ON));
        new Thread(this::work, "atlas").start();
    }

    private final ConnectivityManager.NetworkCallback network = new ConnectivityManager.NetworkCallback() {
        @Override public void onAvailable(Network n) { Link.cut(); hurry(); }
    };
    private final BroadcastReceiver screen = new BroadcastReceiver() {
        @Override public void onReceive(Context c, Intent i) { Link.cut(); hurry(); }
    };

    /** Try the laptop again now, instead of waiting for the next try. */
    void hurry() {
        synchronized (bell) { bell.notifyAll(); }
    }

    private void work() {
        long rest = 1000;
        while (alive) {
            // a line can die without a word. While the phone is in use that's noticed within seconds, else the battery matters more
            boolean used = getSystemService(PowerManager.class).isInteractive();
            int stay = used ? 5 : 25;
            try {
                String next = Link.post(this, "/device", done.put("wait", stay).toString(), stay + 8);
                done = new JSONObject();
                rest = 1000;
                there = true;
                linked(true);
                if (!next.isEmpty() && alive) done = act(new JSONObject(next));
            } catch (Exception e) {
                if (!(e instanceof IOException)) done = new JSONObject();  // refused; when only the line broke, hand it in again
                Log.i("atlas", "no line to the laptop: " + e.getMessage());
                there = false;
                lost = Link.UNPAIRED.equals(e.getMessage()) ? e.getMessage() : AWAY;
                if (rest > 1000) linked(false);  // not at the first: a line often breaks when the screen comes on
                synchronized (bell) {
                    try { bell.wait(rest); } catch (InterruptedException stop) { return; }
                }
                rest = Math.min(rest * 2, used ? 4000 : 300_000);  // the laptop may be off for days
            }
        }
    }

    @Override
    public boolean onUnbind(Intent i) {
        alive = false;
        self = null;
        String text = why + BACK;
        sign(this, false, text);
        Toast.makeText(getApplicationContext(), "ATLAS accessibility: Off. " + text, Toast.LENGTH_LONG).show();
        Context app = getApplicationContext();
        new Thread(() -> {
            try { Link.post(app, "/device", "{\"off\":true}", 5); } catch (Exception e) { /* then the laptop finds out by itself */ }
        }).start();
        hurry();
        try {
            getSystemService(ConnectivityManager.class).unregisterNetworkCallback(network);
            unregisterReceiver(screen);
        } catch (IllegalArgumentException never) { /* it hadn't started */ }
        ring(false);
        if (voice != null) voice.shutdown();
        mouth.shutdownNow();
        return super.onUnbind(i);
    }

    @Override
    public void onAccessibilityEvent(AccessibilityEvent e) {
        if (e.getPackageName() == null) return;
        // a tap on its icon counts as well: then he's off before that app has even started
        boolean icon = e.getEventType() == AccessibilityEvent.TYPE_VIEW_CLICKED && e.getPackageName().toString().contains("launcher")
                && (icon(e.getContentDescription()) || e.getText().stream().anyMatch(this::icon));
        boolean secret = e.getEventType() == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED && e.getClassName() != null && SECRET.matcher(e.getClassName()).find();
        if (icon || secret || PRIVATE.matcher(e.getPackageName()).find()) off();
    }

    /** "CRED", or "CRED, 2 notifications". */
    private boolean icon(CharSequence name) {
        return name != null && icons.contains(name.toString().split(",")[0].trim());
    }

    private void off() {
        why = "You opened something private. ";
        disableSelf();
    }

    // -- is he on? ---------------------------------------------------------------------------

    static final String BACK = "To turn him on again, press Side and Volume up together.";
    private static final String READY = "ATLAS can use this phone. Hold the side button to talk to him.";
    private String why = "";  // he went off
    private static final String AWAY = "But your laptop doesn't answer. Is ATLAS open there, and is Tailscale on?";
    private String lost = AWAY;
    private boolean linked = true;

    /** Switched on in the phone's accessibility settings. */
    static boolean on(Context c) {
        String all = Settings.Secure.getString(c.getContentResolver(), Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES);
        return all != null && all.contains(c.getPackageName() + "/");
    }

    private void linked(boolean now) {
        if (now != linked && alive) sign(this, true, now ? READY : lost);
        linked = now;
    }

    /** The mark at the top of the phone's screen, and what it says when it's pulled down. */
    private static void sign(Context c, boolean on, String text) {
        NotificationManager all = c.getSystemService(NotificationManager.class);
        NotificationChannel state = new NotificationChannel("state", "On or off", NotificationManager.IMPORTANCE_DEFAULT);
        state.setSound(null, null);
        state.setShowBadge(false);
        all.createNotificationChannel(state);
        Intent to = on ? new Intent(c, Main.class) : new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS);
        all.notify(1, new Notification.Builder(c, "state").setSmallIcon(on ? R.drawable.on : R.drawable.off).setContentTitle(on ? "Accessibility: On" : "Accessibility: Off")
                .setContentText(text).setStyle(new Notification.BigTextStyle().bigText(text)).setOngoing(on).setOnlyAlertOnce(true).setShowWhen(false)
                .setContentIntent(PendingIntent.getActivity(c, 0, to, PendingIntent.FLAG_IMMUTABLE)).build());
    }

    /** Once more: he may only just have been allowed to show it. */
    void sign() {
        sign(this, true, READY);
        linked = true;
    }

    @Override public void onInterrupt() { }

    // -- what he can do ----------------------------------------------------------------------

    private JSONObject act(JSONObject c) throws JSONException {
        JSONObject r = new JSONObject().put("id", c.optLong("id"));
        PowerManager.WakeLock awake = getSystemService(PowerManager.class).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "atlas:work");
        awake.acquire(30_000);
        try {
            String what = c.getString("do");
            if (Ask.self != null && Set.of("tree", "tap", "swipe", "type", "enter", "shot", "key", "open", "go").contains(what)) {
                Ask.away();
                for (int i = 0; i < 15 && barred(); i++) Thread.sleep(100);
            }
            if (Set.of("tree", "tap", "swipe", "type", "enter", "shot").contains(what)) {
                if (getSystemService(KeyguardManager.class).isKeyguardLocked()) return r.put("error", "locked");
                if (barred()) return r.put("error", "barred");
            }
            switch (what) {
                case "tree": tree(r); break;
                case "tap": gesture(c.getInt("x"), c.getInt("y"), c.getInt("x"), c.getInt("y"), c.optInt("ms", 60)); break;
                case "swipe": gesture(c.getInt("x"), c.getInt("y"), c.getInt("x2"), c.getInt("y2"), c.optInt("ms", 300)); break;
                case "type": type(c.getString("text"), c.optBoolean("add"), c.optBoolean("enter")); break;
                case "enter": enter(field()); break;
                case "key": if (!performGlobalAction(KEYS.get(c.getString("key")))) throw new IllegalStateException("Android refused"); break;
                case "shot": shot(r, c.optInt("wide", 720)); break;
                case "wake": wake(r); break;
                case "apps": r.put("apps", apps()); break;
                case "open": {
                    if (PRIVATE.matcher(c.getString("pkg")).find()) return r.put("error", "barred");
                    Intent i = getPackageManager().getLaunchIntentForPackage(c.getString("pkg"));
                    if (i == null) throw new IllegalStateException("that app isn't installed");
                    startActivity(i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
                    break;
                }
                case "go": go(c); break;
                case "contacts": r.put("contacts", contacts()); break;
                case "notes": if (Notes.self == null) throw new IllegalStateException(NO_NOTES); r.put("notes", Notes.self.all()); break;
                case "status": status(r); break;
                case "torch": torch(c.getBoolean("on")); break;
                case "volume": volume(c); break;
                case "ringer": getSystemService(AudioManager.class).setRingerMode(Map.of("silent", 0, "vibrate", 1, "normal", 2).get(c.getString("mode"))); break;
                case "media": for (int a : new int[]{KeyEvent.ACTION_DOWN, KeyEvent.ACTION_UP}) getSystemService(AudioManager.class).dispatchMediaKeyEvent(new KeyEvent(a, c.getInt("code"))); break;
                case "ring": ring(c.getBoolean("on")); break;
                case "file": r.put("saved", file(c.getString("ticket"), c.getString("name"), c.getLong("size"))); break;
                case "copy": getSystemService(ClipboardManager.class).setPrimaryClip(ClipData.newPlainText("ATLAS", c.getString("text"))); break;
                case "calls":
                    if (c.getBoolean("on") && Notes.self == null) throw new IllegalStateException(NO_NOTES);
                    Link.kept(this).edit().putBoolean("calls", c.getBoolean("on")).apply();
                    break;
                case "say": say(c); break;
                case "over": mouth.execute(Ask::over); break;
                default: throw new IllegalStateException("this app is too old for that; install the new one");
            }
        } catch (Exception e) {
            r.put("error", e.getMessage() == null ? e.getClass().getSimpleName() : e.getMessage());
        } finally {
            if (awake.isHeld()) awake.release();
        }
        return r;
    }

    /** In his own voice, made on the laptop. While that isn't ready, in the phone's. */
    private void say(JSONObject c) throws JSONException {
        byte[] sound = Base64.decode(c.optString("sound"), Base64.DEFAULT);  // 24 kHz, 16 bits, mono
        String text = c.getString("text");
        int mine = turn;
        if (sound.length == 0) {
            Ask.answer(text);
            voice.speak(text, TextToSpeech.QUEUE_ADD, null, c.optBoolean("ask") ? "ask" : "say");
            return;
        }
        mouth.execute(() -> {
            if (mine != turn) return;
            AudioTrack t = new AudioTrack.Builder()
                    .setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
                    .setAudioFormat(new AudioFormat.Builder().setEncoding(AudioFormat.ENCODING_PCM_16BIT).setSampleRate(24000).setChannelMask(AudioFormat.CHANNEL_OUT_MONO).build())
                    .setBufferSizeInBytes(sound.length).setTransferMode(AudioTrack.MODE_STATIC).build();
            try {
                t.write(sound, 0, sound.length);
                Ask.answer(text);
                t.play();
                for (int at = 0, part = 48 * 60; at < sound.length + 48 * 150 && mine == turn; at += part) {  // 48 bytes a millisecond
                    Ask.loud(loud(sound, at, part));
                    Thread.sleep(60);
                }
                if (mine == turn && c.optBoolean("ask")) listen();
            } catch (InterruptedException off) {
                // he was switched off
            } finally {
                t.release();
            }
        });
    }

    private static float loud(byte[] sound, int from, int many) {
        int most = 0;
        for (int i = from; i + 1 < Math.min(from + many, sound.length); i += 8) most = Math.max(most, Math.abs((sound[i + 1] << 8) | (sound[i] & 255)));
        return most / 32768f;
    }

    /** The user wants to say something. */
    void hush() {
        turn++;
        voice.stop();
    }

    private void listen() {
        startActivity(new Intent(this, Ask.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
    }

    static String label(Context c, String pkg) {
        try {
            PackageManager pm = c.getPackageManager();
            return pm.getApplicationLabel(pm.getApplicationInfo(pkg, 0)).toString();
        } catch (PackageManager.NameNotFoundException e) {
            return pkg;
        }
    }

    // -- the screen --------------------------------------------------------------------------

    private boolean barred() {
        for (AccessibilityWindowInfo w : getWindows()) {
            AccessibilityNodeInfo top = w.getRoot();
            if (top != null && top.getPackageName() != null && BARRED.matcher(top.getPackageName()).find()) return true;
        }
        return false;
    }

    private Point size() {
        Point p = new Point();
        getSystemService(DisplayManager.class).getDisplay(Display.DEFAULT_DISPLAY).getRealSize(p);
        return p;
    }

    private void tree(JSONObject r) throws JSONException {
        AccessibilityNodeInfo top = getRootInActiveWindow();
        JSONArray els = new JSONArray();
        String pkg = top == null || top.getPackageName() == null ? "" : top.getPackageName().toString();
        Point p = size();
        if (top != null) walk(top, els, false, new Rect(0, 0, p.x, p.y));
        r.put("pkg", pkg).put("app", label(this, pkg)).put("w", p.x).put("h", p.y).put("els", els);
    }

    /** What's in view: [name, all its words, kind, left, top, right, bottom, on]. Words inside a button are the button's name. */
    private void walk(AccessibilityNodeInfo n, JSONArray out, boolean inside, Rect all) {
        if (n == null || !n.isVisibleToUser() || out.length() >= 400) return;
        Rect b = new Rect();
        n.getBoundsInScreen(b);
        boolean press = n.isClickable() || n.isLongClickable() || n.isCheckable();
        String own = own(n), kind = n.isEditable() ? "text field" : press ? n.getClassName() != null && n.getClassName().toString().contains("Button") ? "button" : "item" : "text";
        StringBuilder more = new StringBuilder(own);
        if (press && !n.isEditable()) words(n, more, 0);
        String[] parts = more.toString().split("\n");
        if (icon(own) && String.valueOf(n.getPackageName()).contains("launcher")) return;  // nor does he press their icons
        if (b.intersect(all) && b.width() > 3 && b.height() > 3 && (press || n.isEditable() || !own.isEmpty() && !inside)) {
            String state = n.getStateDescription() == null ? "" : n.getStateDescription().toString();
            out.put(new JSONArray().put(parts[0]).put((more + (state.isEmpty() ? "" : "\n" + state)).trim().replace("\n", ", ")).put(kind)
                    .put(b.left).put(b.top).put(b.right).put(b.bottom).put(n.isCheckable() ? n.isChecked() : JSONObject.NULL));
        }
        for (int i = 0; i < n.getChildCount(); i++) walk(n.getChild(i), out, inside || press && more.length() > 0, all);
    }

    private static String own(AccessibilityNodeInfo n) {
        if (n.isPassword()) return "Password";
        CharSequence t = n.getContentDescription();
        if (n.isEditable()) t = t != null ? t : n.getHintText();  // what's written in it stays here
        else if (t == null || t.length() == 0) t = n.getText();
        return t == null ? "" : t.toString().replace('\n', ' ').trim();
    }

    private static void words(AccessibilityNodeInfo n, StringBuilder out, int deep) {
        for (int i = 0; i < n.getChildCount() && out.length() < 300 && deep < 8; i++) {
            AccessibilityNodeInfo k = n.getChild(i);
            if (k == null || !k.isVisibleToUser() || k.isClickable()) continue;
            String t = own(k);
            if (!t.isEmpty()) out.append(out.length() == 0 ? "" : "\n").append(t);
            words(k, out, deep + 1);
        }
    }

    private void gesture(int x, int y, int x2, int y2, int ms) throws InterruptedException {
        Path p = new Path();
        p.moveTo(x, y);
        if (x != x2 || y != y2) p.lineTo(x2, y2);
        CountDownLatch over = new CountDownLatch(1);
        AtomicBoolean ok = new AtomicBoolean();
        boolean sent = dispatchGesture(new GestureDescription.Builder().addStroke(new GestureDescription.StrokeDescription(p, 0, Math.max(1, Math.min(ms, 5000)))).build(), new GestureResultCallback() {
            @Override public void onCompleted(GestureDescription g) { ok.set(true); over.countDown(); }
            @Override public void onCancelled(GestureDescription g) { over.countDown(); }
        }, null);
        if (!sent || !over.await(ms + 3000L, TimeUnit.MILLISECONDS) || !ok.get()) throw new IllegalStateException("you were touching the screen");
    }

    private AccessibilityNodeInfo field() {
        AccessibilityNodeInfo f = findFocus(AccessibilityNodeInfo.FOCUS_INPUT);
        if (f == null || !f.isEditable()) throw new IllegalStateException("no text box is open");
        if (f.isPassword()) throw new IllegalStateException("secret");
        return f;
    }

    private void type(String text, boolean add, boolean enter) {
        AccessibilityNodeInfo f = field();
        String before = !add || f.isShowingHintText() || f.getText() == null ? "" : f.getText().toString();
        Bundle b = new Bundle();
        b.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, before + text);
        if (!f.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, b)) throw new IllegalStateException("that box doesn't take text from me");
        if (enter) enter(f);
    }

    private static void enter(AccessibilityNodeInfo f) {
        if (!f.performAction(AccessibilityNodeInfo.AccessibilityAction.ACTION_IME_ENTER.getId())) throw new IllegalStateException("that box has no Enter");
    }

    private void shot(JSONObject r, int wide) throws Exception {
        for (int tries = 0; ; tries++) {
            CountDownLatch over = new CountDownLatch(1);
            AtomicReference<Bitmap> got = new AtomicReference<>();
            int[] why = {0};
            takeScreenshot(Display.DEFAULT_DISPLAY, Runnable::run, new TakeScreenshotCallback() {
                @Override public void onSuccess(ScreenshotResult s) {
                    Bitmap hard = Bitmap.wrapHardwareBuffer(s.getHardwareBuffer(), s.getColorSpace());
                    if (hard != null) got.set(hard.copy(Bitmap.Config.ARGB_8888, false));
                    s.getHardwareBuffer().close();
                    over.countDown();
                }
                @Override public void onFailure(int code) { why[0] = code; over.countDown(); }
            });
            over.await(4, TimeUnit.SECONDS);
            Bitmap pic = got.get();
            if (pic != null) {
                r.put("w", pic.getWidth()).put("h", pic.getHeight());
                boolean small = wide > 0 && wide < pic.getWidth();
                if (small) pic = Bitmap.createScaledBitmap(pic, wide, pic.getHeight() * wide / pic.getWidth(), true);
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                pic.compress(Bitmap.CompressFormat.JPEG, small ? 60 : 92, out);
                r.put("jpeg", Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP));
                return;
            }
            if (why[0] != ERROR_TAKE_SCREENSHOT_INTERVAL_TIME_SHORT || tries > 5) throw new IllegalStateException("Android didn't allow a picture of this screen");
            Thread.sleep(250);
        }
    }

    private void wake(JSONObject r) throws Exception {
        PowerManager pm = getSystemService(PowerManager.class);
        KeyguardManager lock = getSystemService(KeyguardManager.class);
        if (!pm.isInteractive()) {
            pm.newWakeLock(PowerManager.SCREEN_BRIGHT_WAKE_LOCK | PowerManager.ACQUIRE_CAUSES_WAKEUP, "atlas:wake").acquire(10_000);
            Thread.sleep(900);
        }
        if (lock.isKeyguardLocked() && !lock.isDeviceLocked()) {  // only a swipe is needed, no code or finger
            Point p = size();
            gesture(p.x / 2, p.y * 8 / 10, p.x / 2, p.y * 2 / 10, 250);
            Thread.sleep(700);
        }
        r.put("locked", lock.isKeyguardLocked());
    }

    // -- the rest of the phone -----------------------------------------------------------------

    private JSONArray apps() {
        JSONArray out = new JSONArray();
        PackageManager pm = getPackageManager();
        for (ResolveInfo a : pm.queryIntentActivities(new Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER), 0))
            out.put(new JSONArray().put(a.loadLabel(pm).toString()).put(a.activityInfo.packageName));
        return out;
    }

    private void go(JSONObject c) throws JSONException {
        String action = c.getString("action");
        if (!MAY_START.contains(action) && !action.startsWith("android.settings.")) throw new IllegalStateException("that isn't allowed");
        Intent i = new Intent(action).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        if (c.has("data")) i.setData(Uri.parse(c.getString("data")));
        if (c.has("pkg")) i.setPackage(c.getString("pkg"));
        JSONObject x = c.optJSONObject("extra");
        for (Iterator<String> k = x == null ? null : x.keys(); k != null && k.hasNext(); ) {
            String key = k.next();
            Object v = x.get(key);
            if (v instanceof Integer) i.putExtra(key, (Integer) v);
            else if (v instanceof Boolean) i.putExtra(key, (Boolean) v);
            else i.putExtra(key, v.toString());
        }
        ComponentName to = i.resolveActivity(getPackageManager());
        if ("upi".equals(i.getScheme()) || to != null && PRIVATE.matcher(to.getPackageName()).find()) throw new IllegalStateException("barred");
        startActivity(i);
    }

    private JSONArray contacts() {
        JSONArray out = new JSONArray();
        String name = ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME, number = ContactsContract.CommonDataKinds.Phone.NUMBER;
        try (Cursor c = getContentResolver().query(ContactsContract.CommonDataKinds.Phone.CONTENT_URI, new String[]{name, number}, null, null, name)) {
            while (c != null && c.moveToNext()) out.put(new JSONArray().put(c.getString(0)).put(c.getString(1)));
        } catch (SecurityException e) {
            throw new IllegalStateException("contacts aren't allowed yet; open the ATLAS app and allow them");
        }
        return out;
    }

    private void status(JSONObject r) throws JSONException {
        BatteryManager b = getSystemService(BatteryManager.class);
        r.put("battery", b.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)).put("charging", registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED)).getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) != 0)  // isCharging() is minutes late
               
                .put("locked", getSystemService(KeyguardManager.class).isKeyguardLocked()).put("on", getSystemService(PowerManager.class).isInteractive())
                .put("model", android.os.Build.MODEL).put("android", android.os.Build.VERSION.RELEASE).put("ringer", getSystemService(AudioManager.class).getRingerMode());
        AlarmManager.AlarmClockInfo next = getSystemService(AlarmManager.class).getNextAlarmClock();
        r.put("alarm", next == null ? 0 : next.getTriggerTime());
    }

    private void torch(boolean on) throws Exception {
        CameraManager m = getSystemService(CameraManager.class);
        for (String id : m.getCameraIdList()) {
            if (Boolean.TRUE.equals(m.getCameraCharacteristics(id).get(CameraCharacteristics.FLASH_INFO_AVAILABLE))) {
                m.setTorchMode(id, on);
                return;
            }
        }
        throw new IllegalStateException("this phone has no torch");
    }

    private void volume(JSONObject c) {
        AudioManager a = getSystemService(AudioManager.class);
        int s = AudioManager.STREAM_MUSIC, max = a.getStreamMaxVolume(s);
        int to = c.has("to") ? Math.round(max * c.optInt("to") / 100f) : a.getStreamVolume(s) + Math.round(max * c.optInt("by") / 100f);
        a.setStreamVolume(s, Math.max(0, Math.min(max, to)), AudioManager.FLAG_SHOW_UI);
    }

    /** A file the user sent from the laptop, into this phone's Downloads. Nothing opens it. false = it's still on its way, and a notification says when it's there. */
    private boolean file(String ticket, String said, long size) throws InterruptedException {
        String name = said.replaceAll("[\\\\/:*?\"<>|\\p{Cntrl}]", "_");
        CountDownLatch over = new CountDownLatch(1);
        AtomicBoolean fine = new AtomicBoolean();
        new Thread(() -> {
            PowerManager.WakeLock awake = getSystemService(PowerManager.class).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "atlas:file");
            awake.acquire(15 * 60_000);
            ContentResolver all = getContentResolver();
            ContentValues as = new ContentValues();
            as.put(MediaStore.Downloads.DISPLAY_NAME, name);
            as.put(MediaStore.Downloads.IS_PENDING, 1);
            Uri at = null;
            try {
                at = all.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, as);
                try (OutputStream out = all.openOutputStream(at)) {
                    Link.fetch(this, ticket, out, size);
                }
                as.clear();
                as.put(MediaStore.Downloads.IS_PENDING, 0);
                all.update(at, as, null, null);
                fine.set(true);
                came(name, "From your laptop. It's in Downloads.");
            } catch (Exception e) {
                if (at != null) all.delete(at, null, null);
                came(name + " didn't arrive", "Send it again from your laptop.");
            } finally {
                if (awake.isHeld()) awake.release();
                over.countDown();
            }
        }, "file").start();
        boolean done = over.await(12, TimeUnit.SECONDS);
        if (done && !fine.get()) throw new IllegalStateException("the file didn't arrive");
        return done;
    }

    private void came(String title, String text) {
        NotificationManager all = getSystemService(NotificationManager.class);
        NotificationChannel files = new NotificationChannel("files", "From your laptop", NotificationManager.IMPORTANCE_DEFAULT);
        files.setSound(null, null);
        all.createNotificationChannel(files);
        all.notify(title, 2, new Notification.Builder(this, "files").setSmallIcon(R.drawable.on).setContentTitle(title).setContentText(text).setAutoCancel(true)
                .setContentIntent(PendingIntent.getActivity(this, 1, new Intent(DownloadManager.ACTION_VIEW_DOWNLOADS), PendingIntent.FLAG_IMMUTABLE)).build());
    }

    // -- without the laptop --------------------------------------------------------------------

    static final String ALONE = "I can't reach your laptop. By myself I only open apps, set alarms and timers, and do the torch, volume, battery, time and date.";

    /** One of the few things that need no laptop: the answer, or null when it isn't one of them. It can take a few seconds. */
    String alone(String said) {
        String[] it = Plain.read(said);
        if (it == null) return null;
        try {
            switch (it[0]) {
                case "torch": torch(it[1].equals("on")); return "Torch " + it[1] + ".";
                case "volume": volume(new JSONObject().put(it[1], Integer.parseInt(it[2]))); return "Done.";
                case "time": return "It's " + DateFormat.getTimeFormat(this).format(new Date()) + ".";
                case "date": return "It's " + DateFormat.format("EEEE, d MMMM", new Date()) + ".";
                case "battery": {
                    JSONObject now = new JSONObject();
                    status(now);
                    return "Your phone is at " + now.getInt("battery") + " percent" + (now.getBoolean("charging") ? ", charging." : ".");
                }
                case "timer":
                    go(new JSONObject().put("action", AlarmClock.ACTION_SET_TIMER).put("extra", new JSONObject().put(AlarmClock.EXTRA_LENGTH, Integer.parseInt(it[1])).put(AlarmClock.EXTRA_SKIP_UI, true)));
                    return "Timer started.";
                case "alarm": return alarm(Integer.parseInt(it[1]), Integer.parseInt(it[2]), it[3].equals("tomorrow"));
                default: return start(it[1]);
            }
        } catch (Exception e) {
            return "barred".equals(e.getMessage()) ? HIS : "I couldn't do that: " + (e.getMessage() == null ? "Android refused" : e.getMessage()) + ".";
        }
    }

    private static final String HIS = "I don't touch that app, for safety. Payments, passwords and Secure Folder stay with you.";

    private String start(String app) throws JSONException {
        JSONArray all = apps();
        List<String> names = new ArrayList<>();
        for (int i = 0; i < all.length(); i++) names.add(all.getJSONArray(i).getString(0));
        int i = Plain.pick(names, app);
        if (i < 0) return PRIVATE.matcher(app).find() || app.matches("g(?:oogle)? ?pay") ? HIS : "I don't see " + app + " on this phone.";
        String pkg = all.getJSONArray(i).getString(1);
        if (PRIVATE.matcher(pkg).find()) return HIS;
        Ask.away();
        startActivity(getPackageManager().getLaunchIntentForPackage(pkg).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
        return "Opened " + names.get(i) + ".";
    }

    private String alarm(int hour, int minute, boolean tomorrow) throws Exception {
        Calendar at = Calendar.getInstance();
        at.set(Calendar.HOUR_OF_DAY, hour);
        at.set(Calendar.MINUTE, minute);
        at.set(Calendar.SECOND, 0);
        boolean today = at.getTimeInMillis() > System.currentTimeMillis();
        if (today && tomorrow) return "I can't set an alarm more than a day ahead. Ask me again tomorrow.";  // it would ring a day early
        if (!today) at.add(Calendar.DATE, 1);
        go(new JSONObject().put("action", AlarmClock.ACTION_SET_ALARM).put("extra", new JSONObject().put(AlarmClock.EXTRA_HOUR, hour).put(AlarmClock.EXTRA_MINUTES, minute).put(AlarmClock.EXTRA_SKIP_UI, true)));
        String when = DateFormat.getTimeFormat(this).format(at.getTime()).replace(' ', '\u00a0');  // not half of it on the next line
        for (int i = 0; i < 6; i++) {
            Thread.sleep(500);
            AlarmManager.AlarmClockInfo next = getSystemService(AlarmManager.class).getNextAlarmClock();
            long off = next == null ? Long.MAX_VALUE : next.getTriggerTime() - at.getTimeInMillis();
            if (off < -60_000) return "I asked for " + when + ", but an earlier alarm hides it, so I can't confirm it.";
            if (off <= 60_000) return "Alarm set for " + when + (today ? "." : " tomorrow.");
        }
        return "I couldn't confirm that alarm. Please look in your phone's clock.";
    }

    void speak(String text) {
        voice.speak(text, TextToSpeech.QUEUE_ADD, null, "say");
    }

    /** Loud, also when it's on silent, so it can be found. Half a minute at most. */
    private synchronized void ring(boolean on) {
        if (ringing != null) {
            ringing.release();
            ringing = null;
        }
        if (!on) return;
        AudioManager a = getSystemService(AudioManager.class);
        a.setStreamVolume(AudioManager.STREAM_ALARM, a.getStreamMaxVolume(AudioManager.STREAM_ALARM), 0);
        MediaPlayer p = new MediaPlayer();
        try {
            p.setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_ALARM).build());
            p.setDataSource(this, RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE));
            p.setLooping(true);
            p.prepare();
            p.start();
        } catch (Exception e) {
            p.release();
            throw new IllegalStateException("it wouldn't ring", e);
        }
        ringing = p;
        new Thread(() -> {
            try { Thread.sleep(30_000); } catch (InterruptedException e) { return; }
            synchronized (this) { if (ringing == p) ring(false); }
        }).start();
    }
}
