package atlas.phone;

import android.content.Context;
import android.content.SharedPreferences;
import android.net.ConnectivityManager;
import android.net.LinkAddress;
import android.net.NetworkCapabilities;
import android.net.Uri;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.function.BooleanSupplier;

/** The way to ATLAS on the user's laptop. The phone always calls the laptop: nothing on the phone can be called. */
final class Link {
    static final String ADDRESS = "https?://[a-z0-9-]+(\\.[a-z0-9-]+)*\\.ts\\.net|http://100(\\.\\d{1,3}){3}(:\\d{1,5})?";

    static SharedPreferences kept(Context c) {
        return c.getSharedPreferences("link", Context.MODE_PRIVATE);
    }

    static String base(Context c) {
        return kept(c).getString("base", "");
    }

    private static boolean tailscale(InetAddress a) {
        byte[] b = a.getAddress();
        return b.length == 4 ? (b[0] & 255) == 100 && (b[1] & 0xC0) == 64  // 100.64.0.0/10
                : (b[0] & 255) == 0xfd && (b[1] & 255) == 0x7a && (b[2] & 255) == 0x11 && (b[3] & 255) == 0x5c;
    }

    /** Does that address lead into Tailscale? On a strange Wi-Fi without it, someone else's computer could answer to it. */
    static boolean safe(Context c) {
        try {
            ConnectivityManager net = c.getSystemService(ConnectivityManager.class);
            NetworkCapabilities now = net.getNetworkCapabilities(net.getActiveNetwork());
            if (now == null || !now.hasTransport(NetworkCapabilities.TRANSPORT_VPN) || !base(c).matches(ADDRESS)) return false;
            boolean mine = false;  // is the VPN Tailscale? Only its own gives the phone such an IPv6 address
            for (LinkAddress a : net.getLinkProperties(net.getActiveNetwork()).getLinkAddresses()) mine |= a.getAddress().getAddress().length == 16 && tailscale(a.getAddress());
            for (InetAddress a : InetAddress.getAllByName(Uri.parse(base(c)).getHost())) mine &= tailscale(a);
            return mine;
        } catch (IOException | NullPointerException e) {  // null: the network went away in between
            return false;
        }
    }

    private static volatile HttpURLConnection waiting;

    /** The network changed, or the screen came on: a line from before is probably dead, and it would take a while to notice. */
    static void cut() {
        HttpURLConnection h = waiting;
        if (h != null) new Thread(h::disconnect).start();
    }

    static final String UNPAIRED = "This phone isn't paired with your laptop any more. Open the ATLAS app, and type the code that the Phone button shows on the laptop.";
    static final long MOST = 200L << 20;  // a file, as on the laptop

    private static HttpURLConnection open(Context c, String path, int millis) throws IOException {
        if (!safe(c)) throw new IOException("Tailscale is off");
        HttpURLConnection h = (HttpURLConnection) new URL(base(c) + path).openConnection();
        h.setConnectTimeout(8000);
        h.setReadTimeout(millis);
        h.setInstanceFollowRedirects(false);
        h.setRequestProperty("Cookie", kept(c).getString("key", ""));
        return h;
    }

    /** Is ATLAS there? His page alone would take minutes to notice that the laptop is asleep. */
    static boolean answers(Context c) {
        try {
            HttpURLConnection h = open(c, "/there", 5000);  // any answer will do, also "not paired"
            h.setConnectTimeout(5000);
            try {
                return h.getResponseCode() < 500;
            } finally {
                h.disconnect();
            }
        } catch (IOException e) {
            return false;
        }
    }

    /** A file the user sent from the laptop. */
    static void fetch(Context c, String ticket, OutputStream out, long size) throws IOException {
        HttpURLConnection h = open(c, "/file/" + Uri.encode(ticket), 30_000);
        try {
            if (h.getResponseCode() != 200) throw new IOException("The laptop said " + h.getResponseCode());
            long got = copy(h.getInputStream(), out, () -> false);
            if (got != size) throw new IOException("only a part of it came");
        } finally {
            h.disconnect();
        }
    }

    /** A file the user shared, into the laptop's Downloads. What the laptop says: 200 = it's there. */
    static int send(Context c, String name, InputStream in, BooleanSupplier stop) throws IOException {
        HttpURLConnection h = open(c, "/file", 60_000);
        try {
            h.setRequestMethod("POST");
            h.setRequestProperty("Content-Type", "application/octet-stream");
            h.setRequestProperty("X-Name", Uri.encode(name));
            h.setDoOutput(true);
            h.setChunkedStreamingMode(1 << 16);
            try {
                OutputStream out = h.getOutputStream();
                copy(in, out, stop);
                out.close();
            } catch (IOException e) {
                if (stop.getAsBoolean()) throw e;  // else it may have said no before all of it was there
            }
            return h.getResponseCode();
        } finally {
            h.disconnect();
        }
    }

    private static long copy(InputStream in, OutputStream out, BooleanSupplier stop) throws IOException {
        byte[] part = new byte[1 << 16];
        long all = 0;
        for (int n; (n = in.read(part)) > 0; ) {
            if (stop.getAsBoolean()) throw new IOException("stopped");
            if ((all += n) > MOST) throw new IOException("too big");
            out.write(part, 0, n);
        }
        return all;
    }

    /** What the laptop answers. "" = nothing to do. */
    static String post(Context c, String path, String json, int seconds) throws IOException {
        HttpURLConnection h = open(c, path, seconds * 1000 + json.length() / 50);  // a picture needs time to get there
        boolean fine = false;
        try {
            if (path.equals("/device")) waiting = h;
            h.setRequestMethod("POST");
            h.setRequestProperty("Content-Type", "application/json");
            h.setDoOutput(true);
            byte[] body = json.getBytes(StandardCharsets.UTF_8);
            h.setFixedLengthStreamingMode(body.length);
            try (OutputStream out = h.getOutputStream()) {
                out.write(body);
            }
            if (h.getResponseCode() == 204) {
                fine = true;
                return "";
            }
            if (h.getResponseCode() == 403) throw new IllegalStateException(UNPAIRED);
            if (h.getResponseCode() != 200) throw new IllegalStateException("The laptop said " + h.getResponseCode());
            try (InputStream in = h.getInputStream()) {
                ByteArrayOutputStream all = new ByteArrayOutputStream();
                byte[] part = new byte[8192];
                for (int n; (n = in.read(part)) > 0; ) all.write(part, 0, n);
                fine = true;
                return all.toString("UTF-8");
            }
        } finally {
            if (waiting == h) waiting = null;
            if (!fine) h.disconnect();  // else the next request can use the same line, which is quicker
        }
    }
}
