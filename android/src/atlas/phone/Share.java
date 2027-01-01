package atlas.phone;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.database.Cursor;
import android.net.Uri;
import android.os.Bundle;
import android.provider.OpenableColumns;
import android.text.format.Formatter;
import android.webkit.MimeTypeMap;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.FileNotFoundException;
import java.io.IOException;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.List;

/** The Share button of any app, then ATLAS: files go into the laptop's Downloads, text is copied there. Any app can start this, so nothing goes before the user says so here. */
public class Share extends Activity {
    private final List<Uri> files = new ArrayList<>();
    private final List<String> names = new ArrayList<>();
    private String text = "";
    private AlertDialog box;
    private volatile boolean stop;

    @Override
    protected void onCreate(Bundle before) {
        super.onCreate(before);
        Intent i = getIntent();
        if (before != null) {
            finish();
            return;
        }
        if (Intent.ACTION_SEND_MULTIPLE.equals(i.getAction())) {
            List<Uri> all = i.getParcelableArrayListExtra(Intent.EXTRA_STREAM);
            if (all != null) files.addAll(all);
        } else if (i.getParcelableExtra(Intent.EXTRA_STREAM) != null) {
            files.add(i.getParcelableExtra(Intent.EXTRA_STREAM));
        }
        if (files.isEmpty() && i.getCharSequenceExtra(Intent.EXTRA_TEXT) != null) text = i.getCharSequenceExtra(Intent.EXTRA_TEXT).toString();
        box = new AlertDialog.Builder(this).setTitle("Send to your laptop?").setMessage("One moment").setPositiveButton("Send", null).setNegativeButton("Cancel", null)
                .setOnDismissListener(d -> { stop = true; finish(); }).create();
        box.setCanceledOnTouchOutside(false);
        box.show();
        box.getButton(AlertDialog.BUTTON_POSITIVE).setEnabled(false);
        new Thread(this::look).start();
    }

    /** What is it, and may it go? */
    private void look() {
        String from = getReferrer() == null || getReferrer().getHost() == null ? "" : getReferrer().getHost(), no = "";
        long size = 0;
        if (Hands.PRIVATE.matcher(from).find()) no = "ATLAS takes nothing from payment and password apps.";
        else if (files.isEmpty() && text.trim().isEmpty()) no = "There's nothing in it that can be sent.";
        else if (files.size() > 20) no = "Twenty files at a time is the most.";
        else if (text.length() > 100_000) no = "That's too much text.";
        for (Uri u : files) {
            String who = String.valueOf(u.getAuthority());
            if (!no.isEmpty()) break;
            if (!"content".equals(u.getScheme()) || who.startsWith(getPackageName())) no = "That can't be sent.";  // a path could lead to this app's own key
            else if (Hands.PRIVATE.matcher(who).find()) no = "ATLAS takes nothing from payment and password apps.";
            else {
                long one = name(u);
                size += Math.max(0, one);
                if (one > Link.MOST) no = names.get(names.size() - 1) + " is too big: " + (Link.MOST >> 20) + " megabytes is the most.";
            }
        }
        String wrong = no, what = files.isEmpty() ? text.length() > 200 ? text.substring(0, 200) + "\u2026" : text
                : String.join("\n", names.subList(0, Math.min(5, names.size()))) + (names.size() > 5 ? "\nand " + (names.size() - 5) + " more" : "") + (size > 0 ? "\n" + Formatter.formatShortFileSize(this, size) : "");
        runOnUiThread(() -> {
            if (!wrong.isEmpty()) {
                end(wrong);
                return;
            }
            box.setMessage(what);
            box.getButton(AlertDialog.BUTTON_POSITIVE).setEnabled(true);
            box.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> {
                v.setEnabled(false);
                new Thread(this::send).start();
            });
        });
    }

    /** Keeps its name, and says how big it is. -1 = it doesn't tell. */
    private long name(Uri u) {
        String name = null;
        long size = -1;
        try (Cursor c = getContentResolver().query(u, new String[]{OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE}, null, null, null)) {
            if (c != null && c.moveToFirst()) {
                name = c.getString(0);
                size = c.isNull(1) ? -1 : c.getLong(1);
            }
        } catch (RuntimeException e) { /* then without */ }
        if (name == null || name.isEmpty()) name = "From my phone";
        String end = MimeTypeMap.getSingleton().getExtensionFromMimeType(getContentResolver().getType(u));
        names.add(name.contains(".") || end == null ? name : name + "." + end);
        return size;
    }

    private void send() {
        int there = 0;
        String wrong = "";
        try {
            if (files.isEmpty()) Link.post(this, "/copied", new JSONObject().put("text", text).toString(), 15);
            for (; there < files.size() && wrong.isEmpty(); there++) {
                String now = "Sending " + names.get(there) + (files.size() > 1 ? "\n" + (there + 1) + " of " + files.size() : "");
                runOnUiThread(() -> box.setMessage(now));
                int said;
                try (InputStream in = getContentResolver().openInputStream(files.get(there))) {
                    said = Link.send(this, names.get(there), in, () -> stop);
                }
                if (said == 200) continue;
                wrong = said == 403 ? Link.UNPAIRED : said == 415 ? "Your laptop doesn't take " + names.get(there) + ": only documents, pictures, sound, videos and zip files." : said == 413 ? names.get(there) + " is too big." : said == 507 ? "Your laptop couldn't save it. Is its disk full?" : "Your laptop didn't take it. Is ATLAS there up to date?";
                break;
            }
        } catch (IllegalStateException e) {
            wrong = Link.UNPAIRED.equals(e.getMessage()) ? e.getMessage() : "Your laptop didn't take it. Try again.";
        } catch (FileNotFoundException e) {
            wrong = "This can't be read, so it can't be sent.";
        } catch (IOException e) {
            wrong = "It didn't get there. Is ATLAS open on your laptop, and is Tailscale on?";
        } catch (Exception e) {
            wrong = "This can't be read, so it can't be sent.";
        }
        if (stop) return;
        String said = wrong.isEmpty() || there == 0 ? wrong : there + " of " + files.size() + " went over. " + wrong;
        runOnUiThread(() -> {
            if (!said.isEmpty()) {
                end(said);
                return;
            }
            Toast.makeText(getApplicationContext(), files.isEmpty() ? "Copied on your laptop. Ctrl+V pastes it there." : "It's in your laptop's Downloads.", Toast.LENGTH_LONG).show();
            box.dismiss();
        });
    }

    private void end(String why) {
        box.setTitle("Not sent");
        box.setMessage(why);
        box.getButton(AlertDialog.BUTTON_POSITIVE).setVisibility(android.view.View.GONE);
        box.getButton(AlertDialog.BUTTON_NEGATIVE).setText("Close");
    }

    @Override
    protected void onDestroy() {
        stop = true;
        if (box != null) box.dismiss();
        super.onDestroy();
    }
}
