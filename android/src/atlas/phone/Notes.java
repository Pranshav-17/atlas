package atlas.phone;

import android.app.Notification;
import android.app.Person;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.media.AudioManager;
import android.os.Bundle;
import android.os.Process;
import android.service.notification.NotificationListenerService;
import android.service.notification.StatusBarNotification;
import android.telecom.TelecomManager;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.util.regex.Pattern;

/** The notifications that are showing, when ATLAS is asked for them. Nothing is kept, and nothing is sent by itself but the name of who's calling, if the user switched that on. */
public class Notes extends NotificationListenerService {
    static Notes self;
    /** To get in somewhere: "Your code: 123-456", "Use 482 913 to verify". */
    private static final Pattern CODE = Pattern.compile("(?i)(otp|code|pin|passcode|password|verif|log ?in|sign ?in)[\\s\\S]*\\d(?:[ -]?\\d){3,7}|\\d(?:[ -]?\\d){3,7}[\\s\\S]*(otp|code|pin|passcode|password|verif|log ?in|sign ?in)");

    @Override
    public void onListenerConnected() {
        self = this;
    }

    @Override
    public void onListenerDisconnected() {
        self = null;
    }

    private String told = "";  // the call that was passed on: its notification comes again with every change
    private long when;

    /** The phone rings: who it is, as the phone's own call notification says it. Every other notification is left alone. */
    @Override
    public void onNotificationPosted(StatusBarNotification n) {
        Notification it = n.getNotification();
        if (!Link.kept(this).getBoolean("calls", false) || !Notification.CATEGORY_CALL.equals(it.category) || !n.getUser().equals(Process.myUserHandle()) || !dialer(n.getPackageName())) return;
        Bundle x = it.extras;
        int kind = x.getInt("android.callType"), sound = getSystemService(AudioManager.class).getMode();  // kind 1 = incoming, from Android 12 on; 0 = it doesn't say
        boolean talking = sound == AudioManager.MODE_IN_CALL || sound == AudioManager.MODE_IN_COMMUNICATION;
        if (kind != 1 && (kind != 0 || it.fullScreenIntent == null) || talking) return;  // one that's going on, or that the user makes
        if (told.equals(n.getKey()) && System.currentTimeMillis() - when < 60_000) return;
        told = n.getKey();
        when = System.currentTimeMillis();
        Person who = x.getParcelable("android.callPerson");
        String name = Plain.caller(who == null || who.getName() == null ? "" : who.getName().toString(), x.getCharSequence(Notification.EXTRA_TITLE, "").toString(), x.getCharSequence(Notification.EXTRA_TEXT, "").toString());
        new Thread(() -> {
            try { Link.post(this, "/calling", new JSONObject().put("name", name).toString(), 8); } catch (Exception e) { /* then it only rings */ }
        }).start();
    }

    @Override
    public void onNotificationRemoved(StatusBarNotification n) {
        if (told.equals(n.getKey())) told = "";
    }

    /** The phone's own, not WhatsApp's or anyone else's. */
    private boolean dialer(String pkg) {
        if (pkg.equals(getSystemService(TelecomManager.class).getDefaultDialerPackage())) return true;
        try {
            return pkg.matches(".*(?:incallui|dialer|telecom).*") && (getPackageManager().getApplicationInfo(pkg, 0).flags & ApplicationInfo.FLAG_SYSTEM) != 0;
        } catch (PackageManager.NameNotFoundException e) {
            return false;
        }
    }

    /** [[app, title, text], ...], newest first. */
    JSONArray all() throws JSONException {
        JSONArray out = new JSONArray();
        StatusBarNotification[] now = getActiveNotifications();
        java.util.Arrays.sort(now, (a, b) -> Long.compare(b.getPostTime(), a.getPostTime()));
        for (StatusBarNotification n : now) {
            Notification it = n.getNotification();
            if (!n.getUser().equals(Process.myUserHandle())) continue;  // Secure Folder's
            if (n.getPackageName().equals(getPackageName()) || !n.isClearable() || (it.flags & Notification.FLAG_GROUP_SUMMARY) != 0) continue;
            Bundle x = it.extras;
            String title = x.getCharSequence(Notification.EXTRA_TITLE, "").toString(), text = x.getCharSequence(Notification.EXTRA_TEXT, "").toString();
            if (Hands.BARRED.matcher(n.getPackageName()).find() || CODE.matcher(title + " " + text).find()) {
                title = "something private";
                text = "";
            }
            out.put(new JSONArray().put(Hands.label(this, n.getPackageName())).put(title).put(text));
        }
        return out;
    }
}
