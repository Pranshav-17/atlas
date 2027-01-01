package atlas.phone;

import java.util.List;
import java.util.Locale;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** The few requests this phone understands by itself, for when the laptop can't be reached. Only rules, nothing of Android, so the laptop's self-test can try them. */
final class Plain {
    private static final String NUMBER = "\\d+|an?|half an|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|forty|forty five|fifty|sixty|ninety",
            HOUR = "\\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve", MINUTE = "[0-5]\\d|fifteen|thirty|forty five";
    private static final Pattern POLITE = Pattern.compile("^(?:(?:hey|ok|okay|please|can you|could you|will you|just|atlas)\\b\\W*)+|\\W+(?:please|for me|now|right now|atlas|on (?:my|the|this) phone)$"),
            TORCH = Pattern.compile("(?:(?:turn|switch|put) )?(on|off)(?: the| my)? (?:torch|flash ?light)|(?:(?:turn|switch|put) )?(?:the |my )?(?:torch|flash ?light) (on|off)"),
            LEVEL = Pattern.compile("(?:(?:set|turn|put|change|make) )?(?:up |down )?(?:the |my )?(?:media |music )?volume (?:to |at )?(?:(\\d{1,3})(?: ?%| percent)?|(max|maximum|full))"),
            LOUDER = Pattern.compile("(?:turn )?(?:the |my )?volume (up|down)|turn (up|down)(?: the| my)? volume|(?:(increase|raise)|(decrease|lower|reduce))(?: the| my)? volume|(?:make it )?(louder|quieter)"),
            BATTERY = Pattern.compile("(?:(?:what(?:'s| is)|check|tell me|show(?: me)?|how(?:'s| is)) )?(?:the |my )?(?:phone(?:'s)? )?battery(?: (?:level|percentage|percent|status|left))*|how much (?:battery|charge)(?: (?:do i have|have i got|is))?(?: left)?"),
            TIME = Pattern.compile("(?:what(?:'s| is) )?the time(?: now)?|what time is it|time|tell me the time"),
            DATE = Pattern.compile("(?:what(?:'s| is) )?(?:the |today's )date(?: today)?|what(?:'s| is) today|what (?:day|date) is (?:it|today)(?: today)?|date|tell me the date"),
            TIMER = Pattern.compile("(?:(?:set|start|put)(?: on)?(?: an?| the)? )?(?:timer (?:for |of )?(.+)|(.+?)[ -]timer)"),
            PIECE = Pattern.compile("(" + NUMBER + ")[ -]?(h|m|s|hours?|hrs?|minutes?|mins?|seconds?|secs?)\\b(?: and a half\\b)?(?:,? and |,? )?"),
            ALARM = Pattern.compile("(?:(?:set|create|add|make)(?: an?| the| my)? )?alarm (?:for |at |to )?(.+)|wake me(?: up)? (?:at |by )?(.+)"),
            CLOCK = Pattern.compile("(?:(tomorrow) (?:at )?)?(?:(half|quarter) (past|to) )?(" + HOUR + ")(?:[:. ]?(" + MINUTE + "))?(?: ?o'?clock)?(?: ?([ap])\\.? ?m\\.?)?(?: (?:in the |at )?(morning|afternoon|evening|night))?(?: (tomorrow|today|tonight))?"),
            OPEN = Pattern.compile("(?:open|launch|start)(?: up)?(?: the| my)? (.+?)(?: app)?");

    /** What's to be done, and with what. null = it isn't one of these. */
    static String[] read(String said) {
        String t = said.toLowerCase(Locale.ROOT).replace('\u2019', '\'').trim().replaceAll("\\s+", " ").replaceAll("[.,!? ]+$", "");
        for (String before = ""; !before.equals(t); ) {
            before = t;
            t = POLITE.matcher(t).replaceAll("").trim();
        }
        Matcher m;
        if ((m = TORCH.matcher(t)).matches()) return new String[]{"torch", m.group(1) != null ? m.group(1) : m.group(2)};
        if ((m = LEVEL.matcher(t)).matches()) return new String[]{"volume", "to", m.group(1) == null ? "100" : "" + Math.min(100, Integer.parseInt(m.group(1)))};
        if ((m = LOUDER.matcher(t)).matches()) return new String[]{"volume", "by", "up".equals(m.group(1)) || "up".equals(m.group(2)) || m.group(3) != null || "louder".equals(m.group(5)) ? "15" : "-15"};
        if (BATTERY.matcher(t).matches()) return new String[]{"battery"};
        if (TIME.matcher(t).matches()) return new String[]{"time"};
        if (DATE.matcher(t).matches()) return new String[]{"date"};
        if ((m = TIMER.matcher(t)).matches()) return timer(m.group(1) != null ? m.group(1) : m.group(2));
        if ((m = ALARM.matcher(t)).matches()) return alarm(m.group(1) != null ? m.group(1) : m.group(2));
        if ((m = OPEN.matcher(t)).matches() && !m.group(1).matches(".*\\b(?:and|then|laptop|pc|computer)\\b.*")) return new String[]{"open", m.group(1)};
        return null;
    }

    private static String[] timer(String long_) {
        Matcher m = PIECE.matcher(long_);
        long secs = 0;
        int at = 0;
        while (at < long_.length() && m.find(at) && m.start() == at) {
            int unit = m.group(2).startsWith("h") ? 3600 : m.group(2).startsWith("m") ? 60 : 1;
            secs += m.group(1).equals("half an") ? unit / 2 : (long) number(m.group(1)) * unit;
            if (m.group().contains("and a half")) secs += unit / 2;
            at = m.end();
        }
        return at < long_.length() || secs < 1 || secs > 86400 ? null : new String[]{"timer", "" + secs};  // a day is the most a clock takes
    }

    /** {"alarm", hour, minute, "tomorrow" or ""}. Without am or pm it's the hour as it's said: 7 is seven in the morning. */
    private static String[] alarm(String when) {
        Matcher m = CLOCK.matcher(when);
        if (!m.matches()) return null;
        int hour = number(m.group(4)), minute = m.group(5) == null ? 0 : number(m.group(5));
        if (m.group(2) != null) {
            if (m.group(5) != null) return null;
            minute = m.group(2).equals("half") ? 30 : 15;
            if (m.group(3).equals("to")) {
                if (minute == 30) return null;
                hour = hour == 1 ? 12 : hour - 1;
                minute = 45;
            }
        }
        String part = m.group(7), day = m.group(8);
        boolean night = "night".equals(part) || "tonight".equals(day), am = "a".equals(m.group(6)) || "morning".equals(part) || night && m.group(6) == null && (hour < 5 || hour == 12),
                pm = "p".equals(m.group(6)) || "afternoon".equals(part) || "evening".equals(part) || night && !am;
        if (hour > 23 || am && (pm || hour > 12)) return null;
        if (am && hour == 12) hour = 0;
        else if (pm && hour < 12) hour += 12;
        return new String[]{"alarm", "" + hour, "" + minute, m.group(1) != null || "tomorrow".equals(day) ? "tomorrow" : ""};
    }

    private static int number(String word) {
        if (word.matches("\\d{1,6}")) return Integer.parseInt(word);
        String[] all = {"zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"};
        for (int i = 0; i < all.length; i++) if (all[i].equals(word)) return i;
        switch (word) {
            case "a": case "an": return 1;
            case "fifteen": return 15;
            case "twenty": return 20;
            case "thirty": return 30;
            case "forty": return 40;
            case "forty five": return 45;
            case "fifty": return 50;
            case "sixty": return 60;
            case "ninety": return 90;
            default: return 100_000;  // far too long: refused
        }
    }

    /** Which of these apps is meant: its very name, else what starts with it, else what has it in its name. -1 = none. */
    static int pick(List<String> names, String want) {
        String w = bare(want);
        int best = -1, how = 0;
        for (int i = 0; i < names.size(); i++) {
            String n = bare(names.get(i));
            int now = w.isEmpty() ? 0 : n.equals(w) ? 3 : n.startsWith(w) ? 2 : w.length() > 2 && n.contains(w) ? 1 : 0;
            if (now > how || now == how && now > 0 && n.length() < bare(names.get(best)).length()) {
                best = i;
                how = now;
            }
        }
        return best;
    }

    private static String bare(String name) {
        return name.toLowerCase(Locale.ROOT).replaceAll("[^\\p{L}\\p{N}]", "");
    }

    /** The name on the phone's own notification for a call, whichever line it stands in. "" = no name there. */
    static String caller(String person, String title, String text) {
        for (String s : new String[]{person, title, text})
            if (s != null && !s.trim().isEmpty() && !s.trim().matches("(?i)(?:(?:incoming|phone|voice|video|wi-?fi|hd|dual|sim ?\\d?|4g|5g|volte)\\W*)*(?:call|calling|incoming|ringing)\\W*(?:\\.{3}|\u2026)?|(?i)phone")) return s.trim();
        return "";
    }
}
