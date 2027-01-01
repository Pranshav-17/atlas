package atlas.phone;

import android.animation.ValueAnimator;
import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.LinearGradient;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.RuntimeShader;
import android.graphics.Shader;
import android.graphics.Typeface;
import android.graphics.text.LineBreaker;
import android.os.Build;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.View;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;

/** What's seen while ATLAS listens: a contour map that rises from the lower edge, with hills that follow the voice, and the words on it. */
class Panel extends FrameLayout {
    /** The map by itself. Everything moves towards where it should be, so nothing jumps. */
    static final class Land extends View {
        float rise = 1, voice, turn, sink;  // where it's going; map.glsl says what they mean
        final float[] now = {.3f, 0, 0, 0};
        private final boolean isle, moves = ValueAnimator.areAnimatorsEnabled();
        private final Paint paint = new Paint();
        private Object shader;  // RuntimeShader, from Android 13 on
        private JSONObject look;
        private long before, start = System.nanoTime();

        Land(Context c, boolean isle) {
            super(c);
            this.isle = isle;
            if (!moves || isle) now[0] = 1;
            if (Build.VERSION.SDK_INT >= 33) shader = new RuntimeShader(asset(c, "map.glsl") + "\nhalf4 main(float2 p) { return half4(draw(p)); }");
        }

        void look(JSONObject l) {
            look = l;
            invalidate();
        }

        @Override
        protected void onDraw(Canvas c) {
            long t = System.nanoTime();
            float dt = before == 0 ? .016f : Math.min(.05f, (t - before) / 1e9f);
            before = t;
            float[] to = {rise, voice, turn, sink}, fast = {5, 14, 4, 4};
            for (int i = 0; i < 4; i++) now[i] += (to[i] - now[i]) * (moves ? 1 - (float) Math.exp(-dt * fast[i]) : 1);
            if (Build.VERSION.SDK_INT >= 33) {
                RuntimeShader s = (RuntimeShader) shader;
                s.setFloatUniform("size", getWidth(), getHeight());
                s.setFloatUniform("unit", getResources().getDisplayMetrics().density);
                s.setFloatUniform("time", moves && !isle ? 3 + (t - start) / 1e9f : 3);
                s.setFloatUniform("rise", now[0]);
                s.setFloatUniform("voice", now[1]);
                s.setFloatUniform("turn", now[2]);
                s.setFloatUniform("sink", now[3]);
                s.setFloatUniform("isle", isle ? 1 : 0);
                for (String k : new String[]{"deep", "mid", "high", "ink", "glow"}) {
                    int v = color(look, k);
                    s.setFloatUniform(k, Color.red(v) / 255f, Color.green(v) / 255f, Color.blue(v) / 255f);
                }
                paint.setShader(s);
            } else {
                paint.setShader(new LinearGradient(0, 0, 0, getHeight() * .4f, 0, color(look, "deep"), Shader.TileMode.CLAMP));  // no map there, but the words can be read
            }
            c.drawRect(0, 0, getWidth(), getHeight(), paint);
            if (!isle) postInvalidateOnAnimation();
        }
    }

    /** The button for the looks: three lines of a map. */
    private static final class Rings extends View {
        final Paint ink = new Paint(Paint.ANTI_ALIAS_FLAG);

        Rings(Context c) {
            super(c);
            ink.setStyle(Paint.Style.STROKE);
            ink.setStrokeWidth(1.6f * getResources().getDisplayMetrics().density);
        }

        @Override
        protected void onDraw(Canvas c) {
            for (int r = 1; r < 4; r++) {
                Path p = new Path();
                for (int i = 0; i <= 60; i++) {
                    double a = i * Math.PI / 30, far = getWidth() * (r * .082 + .012 * r * Math.sin(a * 2 + .6) + .007 * r * Math.sin(a * 3 + 2));
                    float x = (float) (getWidth() * (.5 + .02 * (3 - r)) + far * Math.cos(a)), y = (float) (getHeight() * (.5 - .02 * (3 - r)) + far * Math.sin(a) * .9);
                    if (i == 0) p.moveTo(x, y);
                    else p.lineTo(x, y);
                }
                c.drawPath(p, ink);
            }
        }
    }

    final Land land;
    private final TextView title, words;
    private final LinearLayout looks;
    private final Rings button;
    private final JSONArray all;
    private Runnable tapped = () -> { }, left = () -> { };

    Panel(Context c) {
        super(c);
        all = looks(c);
        land = new Land(c, false);
        land.setOnClickListener(v -> tapped.run());
        addView(land, new LayoutParams(-1, 0, Gravity.BOTTOM));
        LinearLayout text = new LinearLayout(c);
        text.setOrientation(LinearLayout.VERTICAL);
        title = new TextView(c);
        title.setTextSize(14);
        title.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        words = new TextView(c);
        words.setMaxLines(5);
        words.setEllipsize(TextUtils.TruncateAt.END);
        words.setLineSpacing(0, 1.08f);
        words.setBreakStrategy(LineBreaker.BREAK_STRATEGY_BALANCED);  // no single word on the last line
        words.setAccessibilityLiveRegion(ACCESSIBILITY_LIVE_REGION_POLITE);
        looks = new LinearLayout(c);
        looks.setVisibility(GONE);
        LinearLayout row = new LinearLayout(c);
        row.setGravity(Gravity.CENTER_VERTICAL);
        row.addView(title, new LinearLayout.LayoutParams(0, -2, 1));
        button = new Rings(c);
        button.setContentDescription("Change the look");
        button.setOnClickListener(v -> choose());
        row.addView(button, new LinearLayout.LayoutParams(dp(48), dp(48)));
        text.addView(row);
        text.addView(words);
        text.addView(looks);
        addView(text, new LayoutParams(-1, -2, Gravity.BOTTOM));
        for (int i = 0; i < all.length(); i++) {
            JSONObject l = all.optJSONObject(i);
            LinearLayout one = new LinearLayout(c);
            one.setOrientation(LinearLayout.VERTICAL);
            one.setGravity(Gravity.CENTER_HORIZONTAL);
            Land small = new Land(c, true);
            small.look(l);
            one.addView(small, new LinearLayout.LayoutParams(-1, dp(72)));
            TextView name = new TextView(c);
            name.setText(l.optString("name"));
            name.setTextSize(13);
            name.setGravity(Gravity.CENTER);
            one.addView(name);
            one.setOnClickListener(v -> {
                Link.kept(c).edit().putString("look", l.optString("id")).apply();
                look(l);
            });
            looks.addView(one, new LinearLayout.LayoutParams(0, -2, 1));
        }
        setOnClickListener(v -> left.run());
        setOnApplyWindowInsetsListener((v, in) -> {
            text.setPadding(dp(28), 0, dp(20), dp(26) + in.getSystemWindowInsetBottom());
            return in;
        });
        text.setPadding(dp(28), 0, dp(20), dp(26));
        look(kept(c, all));
    }

    /** The look the user chose, or else the first. */
    static JSONObject kept(Context c, JSONArray all) {
        String id = Link.kept(c).getString("look", "");
        for (int i = 0; i < all.length(); i++) if (all.optJSONObject(i).optString("id").equals(id)) return all.optJSONObject(i);
        return all.optJSONObject(0);
    }

    static JSONArray looks(Context c) {
        try {
            return new JSONArray(asset(c, "looks.json"));
        } catch (JSONException e) {
            throw new IllegalStateException(e);  // it's part of the app
        }
    }

    void on(Runnable tapped, Runnable left) {
        this.tapped = tapped;
        this.left = left;
    }

    private void look(JSONObject l) {
        land.look(l);
        button.ink.setColor(color(l, "soft"));
        button.invalidate();
        title.setTextColor(color(l, "soft"));
        words.setTextColor(color(l, "text"));
        for (int i = 0; i < looks.getChildCount(); i++) {
            boolean it = all.optJSONObject(i) == l;
            TextView name = (TextView) ((LinearLayout) looks.getChildAt(i)).getChildAt(1);
            name.setTextColor(color(l, it ? "text" : "soft"));
            name.setTypeface(Typeface.create(it ? "sans-serif-medium" : "sans-serif", Typeface.NORMAL));
            looks.getChildAt(i).setSelected(it);
        }
    }

    /** One line that says what's going on, and below it what was said. */
    void show(String what, String text) {
        looks.setVisibility(GONE);
        words.setVisibility(text.isEmpty() ? GONE : VISIBLE);
        title.setText(what);
        words.setTextSize(text.length() > 110 ? 18 : text.length() > 70 ? 21 : 25);
        words.setText(text);
    }

    boolean choosing() {
        return looks.getVisibility() == VISIBLE;
    }

    void choose() {
        show("Choose a look, then tap the map to talk", "");
        land.voice = .35f;  // so there's something to see
        land.turn = land.sink = 0;
        looks.setVisibility(VISIBLE);
        chosen.run();
    }

    Runnable chosen = () -> { };  // he stops listening meanwhile

    @Override
    protected void onMeasure(int w, int h) {
        land.getLayoutParams().height = Math.min(MeasureSpec.getSize(h), Math.round(MeasureSpec.getSize(w) * 1.2f));
        super.onMeasure(w, h);
    }

    @Override
    protected void dispatchDraw(Canvas c) {
        c.drawColor(Color.argb(Math.round(90 * Math.max(0, Math.min(1, land.now[0] * 1.6f - .5f))), 0, 0, 0));  // what's behind steps back
        super.dispatchDraw(c);
        if (Math.abs(land.now[0] - land.rise) > .01f) postInvalidateOnAnimation();
    }

    /** Back under water. */
    void sink() {
        land.rise = land.voice = 0;
        invalidate();
    }

    private int dp(int n) {
        return Math.round(n * getResources().getDisplayMetrics().density);
    }

    static int color(JSONObject look, String name) {
        return Color.parseColor(look.optString(name));
    }

    static String asset(Context c, String name) {
        try (InputStream in = c.getAssets().open(name)) {
            byte[] all = new byte[in.available()];
            int n = 0;
            while (n < all.length) n += in.read(all, n, all.length - n);
            return new String(all, StandardCharsets.UTF_8);
        } catch (IOException e) {
            throw new IllegalStateException(e);  // it's part of the app
        }
    }
}
