package atlas.phone;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.app.role.RoleManager;
import android.content.ComponentName;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.database.ContentObserver;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.provider.Settings;
import android.text.InputType;
import android.view.WindowInsetsController;
import android.webkit.CookieManager;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;

import org.json.JSONObject;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/** ATLAS's page from the laptop, or the app's own copy of it. The page shows how things stand on this phone, and asks for the phone's settings with atlas: links. */
public class Main extends Activity {
    private static final String AWAY = "Your laptop doesn't answer. Is it awake, is ATLAS open there, and is Tailscale on?";
    private WebView page;
    private final ContentObserver switched = new ContentObserver(new Handler(Looper.getMainLooper())) {
        @Override public void onChange(boolean self) { tell(); }
    };

    @Override
    protected void onCreate(Bundle before) {
        super.onCreate(before);
        page = new WebView(this);
        page.setBackgroundColor(0xFF03070D);
        page.getSettings().setJavaScriptEnabled(true);
        page.getSettings().setDomStorageEnabled(true);
        page.getSettings().setAllowFileAccess(false);
        page.getSettings().setUserAgentString(page.getSettings().getUserAgentString() + " AtlasApp3");  // 2: it can do a few things without the laptop, 3: the page shows the switches
        page.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                String does = "atlas".equals(r.getUrl().getScheme()) ? r.getUrl().getSchemeSpecificPart() : "";
                if (does.equals("ask")) startActivity(new Intent(Main.this, Ask.class));
                else if (does.equals("again")) load();
                else if (does.equals("access")) startActivity(new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS));  // only the phone's own settings can switch it
                else if (does.equals("calls")) calls();
                else if (does.equals("address")) address();
                else if (does.matches("todo\\?\\d")) {
                    List<Runnable> all = new ArrayList<>(todo().values());
                    int i = does.charAt(5) - '0';
                    if (i < all.size()) all.get(i).run();
                }
                else if (does.startsWith("alone?")) alone(does.substring(6));
                return !Link.base(Main.this).equals(r.getUrl().getScheme() + "://" + r.getUrl().getAuthority());  // nothing but his own page in here
            }

            @Override
            public void onPageFinished(WebView v, String url) {
                keep();  // it loads again once it is paired
                wear();
                tell();
            }

            @Override
            public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError e) {
                if (r.isForMainFrame()) lost(AWAY);
            }

            @Override
            public void onReceivedHttpError(WebView v, WebResourceRequest r, WebResourceResponse e) {
                if (r.isForMainFrame() && e.getStatusCode() >= 500) lost("ATLAS isn't open on your laptop.");  // Tailscale answers for it
            }
        });
        setContentView(page);
    }

    @Override
    protected void onResume() {
        super.onResume();
        getContentResolver().registerContentObserver(Settings.Secure.getUriFor(Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES), false, switched);
        if (Hands.self != null) Hands.self.sign();
        tell();
        wear();
        if (Link.base(this).isEmpty()) {
            if (page.getUrl() == null) lost("Enter your laptop's address first.");
            address();
        } else if (page.getUrl() == null || !page.getUrl().startsWith("http")) load();
        keep();
    }

    @Override
    protected void onPause() {
        super.onPause();
        getContentResolver().unregisterContentObserver(switched);
        keep();
    }

    /** The page is paired with a cookie; his hands use the same one. */
    private void keep() {
        String key = Link.base(this).isEmpty() ? null : CookieManager.getInstance().getCookie(Link.base(this));
        if (key != null && !key.equals(Link.kept(this).getString("key", ""))) Link.kept(this).edit().putString("key", key).apply();
        if (Hands.self != null) Hands.self.hurry();
    }

    /** The look that was chosen on the listening screen. */
    private void wear() {
        JSONObject look = Panel.kept(this, Panel.looks(this));
        int deep = Panel.color(look, "deep"), light = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
        getWindow().setStatusBarColor(deep);
        getWindow().setNavigationBarColor(deep);
        getWindow().getInsetsController().setSystemBarsAppearance(Color.luminance(deep) > .5 ? light : 0, light);
        page.setBackgroundColor(deep);
        page.evaluateJavascript("document.documentElement.dataset.look = '" + look.optString("id") + "'", null);
    }

    private void load() {
        new Thread(() -> {
            boolean safe = Link.safe(this), there = safe && Link.answers(this);
            runOnUiThread(() -> {
                if (there) page.loadUrl(Link.base(this) + "/");
                else lost(safe ? AWAY : "Tailscale is off on this phone, so your laptop can't be reached. Turn it on, then try again.");
            });
        }).start();
    }

    /** The app's own copy of the page, for what he can do by himself. */
    private void lost(String why) {
        JSONObject look = Panel.kept(this, Panel.looks(this));
        StringBuilder colors = new StringBuilder();
        for (String k : new String[]{"deep", "mid", "high", "ink", "glow", "soft", "text"}) colors.append("--").append(k).append(':').append(look.optString(k)).append(';');
        page.loadDataWithBaseURL(null, Panel.asset(this, "phone.html").replace("/*looks*/", ":root{" + colors + "}").replace("/*alone*/''", JSONObject.quote(why)), "text/html", "utf-8", null);
    }

    /** Typed while the laptop can't be reached. */
    private void alone(String text) {
        new Thread(() -> {
            Hands h = Hands.self;
            String did = h == null ? "Accessibility is off. " + Hands.BACK : h.alone(text), say = did == null ? Hands.ALONE : did;
            runOnUiThread(() -> page.evaluateJavascript("line('atlas', " + JSONObject.quote(say) + ")", null));
        }).start();
    }

    private boolean notes() {
        String all = Settings.Secure.getString(getContentResolver(), "enabled_notification_listeners");
        return all != null && all.contains(getPackageName() + "/");
    }

    private Intent reading() {
        return new Intent(Settings.ACTION_NOTIFICATION_LISTENER_DETAIL_SETTINGS).putExtra(Settings.EXTRA_NOTIFICATION_LISTENER_COMPONENT_NAME, new ComponentName(this, Notes.class).flattenToString());
    }

    private void address() {
        EditText in = new EditText(this);
        in.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        in.setHint("http://100.…");
        in.setText(Link.base(this));
        new AlertDialog.Builder(this).setTitle("Your laptop's address").setMessage("Press PHONE in ATLAS's window on the laptop. It shows the address.").setView(in)
                .setPositiveButton("OK", (d, w) -> {
                    String at = in.getText().toString().trim().toLowerCase(Locale.ROOT).replaceAll("/+$", "");
                    if (!at.startsWith("http")) at = "http://" + at;
                    if (!at.matches(Link.ADDRESS)) { address(); return; }
                    Link.kept(this).edit().putString("base", at).putString("key", "").apply();
                    load();
                    tell();
                }).show();
    }

    /** Says who's calling, on the laptop: on or off. */
    private void calls() {
        boolean on = !(notes() && Link.kept(this).getBoolean("calls", false));
        if (on && !notes()) startActivity(reading());  // he only knows it from that notification
        else Link.kept(this).edit().putBoolean("calls", on).apply();
        tell();
    }

    /** What still has to be allowed on this phone, and how. */
    private Map<String, Runnable> todo() {
        Map<String, Runnable> all = new LinkedHashMap<>();
        if (!notes()) all.put("Let him read notifications", () -> startActivity(reading()));
        if (checkSelfPermission(Manifest.permission.READ_CONTACTS) != PackageManager.PERMISSION_GRANTED || checkSelfPermission(Manifest.permission.CALL_PHONE) != PackageManager.PERMISSION_GRANTED)
            all.put("Let him find contacts and call", () -> requestPermissions(new String[]{Manifest.permission.READ_CONTACTS, Manifest.permission.CALL_PHONE}, 1));
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED)
            all.put("Show a mark while accessibility is on", () -> requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 1));
        if (!getSystemService(PowerManager.class).isIgnoringBatteryOptimizations(getPackageName()))
            all.put("Keep him reachable while the screen is off", () -> startActivity(new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:" + getPackageName()))));
        if (!getSystemService(RoleManager.class).isRoleHeld(RoleManager.ROLE_ASSISTANT)) all.put("Make him this phone's assistant", () -> startActivity(new Intent(Settings.ACTION_VOICE_INPUT_SETTINGS)));
        return all;
    }

    /** How things stand on this phone, for the page to show. */
    private void tell() {
        Map<String, Object> now = new HashMap<>();
        now.put("access", Hands.on(this));
        now.put("calls", notes() && Link.kept(this).getBoolean("calls", false));
        now.put("todo", new ArrayList<>(todo().keySet()));
        now.put("address", Link.base(this));
        page.evaluateJavascript("window.app && app(" + new JSONObject(now) + ")", null);
    }

    @Override
    public void onRequestPermissionsResult(int request, String[] what, int[] how) {
        if (Hands.self != null) Hands.self.sign();
        tell();
    }

    @Override
    public void onBackPressed() {
        moveTaskToBack(true);
    }
}
