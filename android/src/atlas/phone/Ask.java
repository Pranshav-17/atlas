package atlas.phone;

import android.Manifest;
import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.speech.RecognitionListener;
import android.speech.RecognizerIntent;
import android.speech.SpeechRecognizer;
import android.view.HapticFeedbackConstants;
import android.widget.Toast;

import org.json.JSONObject;

import java.util.ArrayList;
import java.util.Locale;

/** Hold the side button and talk. The phone's own speech recognition listens, without the internet; ATLAS on the laptop does the rest. */
public class Ask extends Activity {
    private static final int LISTENING = 0, THINKING = 1, ANSWER = 2, STUCK = 3;
    static volatile Ask self;
    private static boolean own = true;  // Android's recognition inside the phone, until it turns out not to know the language

    private final Handler later = new Handler(Looper.getMainLooper());
    private Panel panel;
    private SpeechRecognizer ear;
    private int state;
    private boolean elsewhere;  // a dialog of the phone is on top
    private String heard = "";

    @Override
    protected void onCreate(Bundle before) {
        super.onCreate(before);
        self = this;
        getWindow().setDecorFitsSystemWindows(false);
        getWindow().setNavigationBarContrastEnforced(false);
        panel = new Panel(this);
        panel.on(this::tap, this::leave);
        panel.chosen = this::deaf;
        setContentView(panel);
        if (before == null) listen();
        else finish();
    }

    @Override
    protected void onNewIntent(Intent i) {
        super.onNewIntent(i);
        listen();
    }

    // -- listening ---------------------------------------------------------------------------

    private void listen() {
        later.removeCallbacksAndMessages(null);
        if (Hands.self == null) {  // off: he couldn't do anything, or answer
            stuck("Accessibility is off", Hands.BACK);
        } else if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            elsewhere = true;
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, 1);
        } else {
            Hands.self.hush();
            if (there() && !SpeechRecognizer.isRecognitionAvailable(this)) google();
            else start();
        }
    }

    @Override
    public void onRequestPermissionsResult(int request, String[] what, int[] how) {
        elsewhere = false;
        if (how.length > 0 && how[0] == PackageManager.PERMISSION_GRANTED) listen();
        else google();  // its dialog has a permission of its own
    }

    /** Does the laptop answer? If it doesn't, only recognition inside the phone may listen: what's said then must not go to Google either. */
    private static boolean there() {
        return Hands.self != null && Hands.self.there;
    }

    private static Intent speech() {
        String lang = Locale.getDefault().getLanguage().equals("en") ? Locale.getDefault().toLanguageTag() : "en-IN";
        return new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
                .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                .putExtra(RecognizerIntent.EXTRA_LANGUAGE, lang)
                .putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true)
                .putExtra(RecognizerIntent.EXTRA_PREFER_OFFLINE, true);  // what is said stays on the phone
    }

    private void start() {
        boolean inside = own && Build.VERSION.SDK_INT >= 31 && SpeechRecognizer.isOnDeviceRecognitionAvailable(this);
        if (!inside && !there()) {
            google();
            return;
        }
        deaf();
        to(LISTENING, "Listening", "");
        heard = "";
        ear = inside ? SpeechRecognizer.createOnDeviceSpeechRecognizer(this) : SpeechRecognizer.createSpeechRecognizer(this);
        SpeechRecognizer mine = ear;
        ear.setRecognitionListener(new RecognitionListener() {
            @Override public void onReadyForSpeech(Bundle b) { panel.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP); }
            @Override public void onBeginningOfSpeech() { }
            @Override public void onRmsChanged(float db) { if (ear == mine) panel.land.voice = Math.max(0, Math.min(1, db / 10)); }
            @Override public void onBufferReceived(byte[] b) { }
            @Override public void onEndOfSpeech() { panel.land.voice = 0; }
            @Override public void onEvent(int type, Bundle b) { }

            @Override
            public void onPartialResults(Bundle b) {
                if (ear != mine || first(b).isEmpty()) return;
                heard = first(b);
                panel.show("Listening", heard);
            }

            @Override
            public void onResults(Bundle b) {
                if (ear == mine) said(first(b).isEmpty() ? heard : first(b));
            }

            @Override
            public void onError(int why) {
                if (ear != mine) return;
                if (why == SpeechRecognizer.ERROR_NO_MATCH || why == SpeechRecognizer.ERROR_SPEECH_TIMEOUT) {
                    said(heard);
                } else if (inside) {
                    own = false;
                    start();
                } else {
                    google();
                }
            }
        });
        ear.startListening(speech());
    }

    private static String first(Bundle b) {
        ArrayList<String> all = b == null ? null : b.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION);
        return all == null || all.isEmpty() || all.get(0) == null ? "" : all.get(0).trim();
    }

    private void deaf() {
        later.removeCallbacksAndMessages(null);
        SpeechRecognizer was = ear;
        ear = null;
        if (was != null) was.destroy();
    }

    /** When nothing else on this phone can listen for him. */
    private void google() {
        deaf();
        if (!there()) {
            stuck("No connection", "I can't reach your laptop, and this phone doesn't understand speech by itself. Type it in the ATLAS app instead.");
            return;
        }
        try {
            elsewhere = true;
            startActivityForResult(speech().putExtra(RecognizerIntent.EXTRA_PROMPT, "ATLAS"), 1);
        } catch (ActivityNotFoundException e) {
            elsewhere = false;
            stuck("I can't hear you", "This phone has no speech recognition. Install Google's app.");
        }
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        elsewhere = false;
        ArrayList<String> all = data == null ? null : data.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS);
        if (result != RESULT_OK || all == null || all.isEmpty()) leave();
        else said(all.get(0));
    }

    // -- asking ------------------------------------------------------------------------------

    private void said(String text) {
        deaf();
        if (text.isEmpty()) {
            stuck("I didn't hear anything", "Tap the map and say it again.");
            return;
        }
        to(THINKING, "One moment", text);
        later.postDelayed(this::leave, 90_000);  // he's still at it, and says when it's done
        Context app = getApplicationContext();
        new Thread(() -> {
            Hands h = Hands.self;
            String did = h == null || h.there ? null : h.alone(text), why = Hands.ALONE;  // it hasn't answered for a while: don't wait for it
            if (did == null) {
                try {
                    Link.post(app, "/ask", new JSONObject().put("text", text).toString(), 15);
                    return;
                } catch (IllegalStateException e) {  // it's there, and refused
                    why = Link.UNPAIRED.equals(e.getMessage()) ? e.getMessage() : "Your laptop didn't take that. Is ATLAS there up to date?";
                } catch (Exception e) {
                    did = h == null ? null : h.alone(text);
                }
            }
            String answer = did, wrong = why;
            later.post(() -> {
                if (self != this) {  // it's doing it: the app he opened is in front
                    if (answer == null) Toast.makeText(app, wrong, Toast.LENGTH_LONG).show();
                } else if (state == THINKING && answer == null) {
                    stuck(wrong.equals(Hands.ALONE) ? "No connection" : "Not done", wrong);
                } else if (state == THINKING) {
                    to(ANSWER, "ATLAS, without your laptop", answer);
                    h.speak(answer);
                    later.postDelayed(this::leave, 6000);
                }
            });
        }).start();
    }

    /** He says this now. */
    static void answer(String text) {
        on(a -> { if (a.state == THINKING || a.state == ANSWER) a.to(ANSWER, "ATLAS", text); });
    }

    /** How loud he is, 0 to 1. */
    static void loud(float voice) {
        on(a -> { if (a.state == ANSWER && !a.panel.choosing()) a.panel.land.voice = voice; });
    }

    /** That was all: time to read it, then the screen is the user's again. */
    static void over() {
        on(a -> {
            if (a.state == THINKING) a.leave();
            else if (a.state == ANSWER && !a.panel.choosing()) a.later.postDelayed(a::leave, 1800);
        });
    }

    /** He needs the screen himself. */
    static void away() {
        on(a -> { if (a.state != LISTENING) a.gone(); });
    }

    private interface What { void with(Ask a); }

    private static void on(What do_) {
        Ask a = self;
        if (a != null) a.later.post(() -> { if (self == a) do_.with(a); });
    }

    // -- the screen --------------------------------------------------------------------------

    private void to(int next, String title, String text) {
        later.removeCallbacksAndMessages(null);
        state = next;
        panel.land.rise = 1;
        panel.land.voice = 0;
        panel.land.turn = next == THINKING ? 1 : 0;
        panel.land.sink = next == STUCK ? 1 : 0;
        panel.show(title, text);
    }

    private void stuck(String title, String text) {
        to(STUCK, title, text);
        later.postDelayed(this::leave, 12_000);
    }

    private void tap() {
        if (state == LISTENING && !panel.choosing() && ear != null) ear.stopListening();  // that was all, go
        else listen();
    }

    private void leave() {
        deaf();
        panel.sink();
        later.postDelayed(this::gone, 260);
    }

    private void gone() {
        finish();
        overridePendingTransition(0, 0);
    }

    @Override
    public void onBackPressed() {
        leave();
    }

    @Override
    protected void onStop() {
        super.onStop();
        if (!elsewhere) finish();  // something else is in front now, and nothing listens behind it
    }

    @Override
    protected void onDestroy() {
        deaf();
        if (self == this) self = null;
        super.onDestroy();
    }
}
