package atlas.phone;

import android.app.PendingIntent;
import android.content.Intent;
import android.graphics.drawable.Icon;
import android.os.Build;
import android.provider.Settings;
import android.service.quicksettings.Tile;
import android.service.quicksettings.TileService;

/** Among the quick settings: is ATLAS on? A tap only opens the phone's own setting for him, because only the user switches him on. */
public class Quick extends TileService {
    @Override
    public void onStartListening() {
        Tile t = getQsTile();
        boolean on = Hands.on(this);
        t.setState(on ? Tile.STATE_ACTIVE : Tile.STATE_INACTIVE);
        t.setLabel("ATLAS");
        t.setSubtitle(on ? "On" : "Off");
        t.setContentDescription(on ? "ATLAS accessibility: On" : "ATLAS accessibility: Off");
        t.setIcon(Icon.createWithResource(this, on ? R.drawable.on : R.drawable.off));
        t.updateTile();
    }

    @Override
    public void onClick() {
        unlockAndRun(() -> {
            Intent to = new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            if (Build.VERSION.SDK_INT >= 34) startActivityAndCollapse(PendingIntent.getActivity(this, 2, to, PendingIntent.FLAG_IMMUTABLE));
            else startActivityAndCollapse(to);
        });
    }
}
