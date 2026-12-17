package io.github.bittahbandit1.encore.builder;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.provider.Settings;
import android.text.TextUtils;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.io.File;
import java.io.FileWriter;
import java.io.IOException;
import java.io.PrintWriter;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.text.SimpleDateFormat;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Date;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Encore on Android without a game inside: finds the player's firmware and games in Documents/Encore/Import, decrypts
 *  them, recompiles and builds each game here on the phone, and plays it (GameActivity). */
public class BuilderActivity extends Activity {
    static final int BG = 0xff0d0f1a, CARD = 0xff1a1d2e, ACCENT = 0xff3fb6e8, TEXT = 0xffe8ecf4, DIM = 0xff9aa3b8;
    static final String[][] NAMES = {{"PCSE00764", "Persona 4: Dancing All Night"}, {"PCSE01274", "Persona 3: Dancing in Moonlight"},
                                     {"PCSE01275", "Persona 5: Dancing in Starlight"}};

    Tools tools;
    final ExecutorService work = Executors.newSingleThreadExecutor();
    volatile boolean busy;
    TextView status, logView;
    ScrollView logScroll;
    LinearLayout games, actions;
    Button buildButton, stopButton, filesButton;
    final ArrayDeque<String> lines = new ArrayDeque<>();
    PrintWriter logOut;

    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        tools = new Tools(this);
        try { logOut = new PrintWriter(new FileWriter(tools.logFile(), true), true); } catch (IOException ignored) {}
        setContentView(layout());
        refresh();
        prepare(getIntent());
    }

    @Override protected void onNewIntent(Intent i) { super.onNewIntent(i); setIntent(i); prepare(i); }

    @Override protected void onResume() { super.onResume(); refresh(); }

    // ---- the screen

    int dp(float v) { return (int) TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v, getResources().getDisplayMetrics()); }

    TextView text(String s, float sp, int color, boolean bold) {
        TextView t = new TextView(this); t.setText(s); t.setTextSize(sp); t.setTextColor(color);
        if (bold) t.setTypeface(Typeface.DEFAULT_BOLD);
        return t;
    }

    Button button(String s, View.OnClickListener l) {
        Button btn = new Button(this); btn.setText(s); btn.setAllCaps(false); btn.setTextColor(BG); btn.setTextSize(15);
        GradientDrawable g = new GradientDrawable(); g.setColor(ACCENT); g.setCornerRadius(dp(8)); btn.setBackground(g);
        btn.setPadding(dp(18), dp(8), dp(18), dp(8)); btn.setOnClickListener(l);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.setMargins(0, 0, dp(10), 0); btn.setLayoutParams(lp);
        return btn;
    }

    View layout() {
        LinearLayout root = new LinearLayout(this); root.setOrientation(LinearLayout.HORIZONTAL); root.setBackgroundColor(BG);
        root.setPadding(dp(20), dp(16), dp(20), dp(16));
        LinearLayout left = new LinearLayout(this); left.setOrientation(LinearLayout.VERTICAL);
        root.addView(left, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.MATCH_PARENT, 1f));
        left.addView(text("Encore", 30, TEXT, true));
        left.addView(text("Builder · " + versionName(), 13, DIM, false));
        status = text("", 14, TEXT, false); status.setPadding(0, dp(12), 0, dp(12));
        left.addView(status);
        actions = new LinearLayout(this); actions.setOrientation(LinearLayout.HORIZONTAL);
        filesButton = button("Allow file access", v -> askFiles());
        buildButton = button("Build", v -> start(this::scanAndBuild));
        stopButton = button("Stop", v -> { tools.cancel(); say("Stopping…"); });
        actions.addView(filesButton); actions.addView(buildButton); actions.addView(stopButton);
        left.addView(actions);
        TextView gh = text("Your games", 16, TEXT, true); gh.setPadding(0, dp(18), 0, dp(6)); left.addView(gh);
        ScrollView gs = new ScrollView(this);
        games = new LinearLayout(this); games.setOrientation(LinearLayout.VERTICAL); gs.addView(games);
        left.addView(gs, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
        logScroll = new ScrollView(this);
        GradientDrawable lg = new GradientDrawable(); lg.setColor(CARD); lg.setCornerRadius(dp(10)); logScroll.setBackground(lg);
        logScroll.setPadding(dp(10), dp(8), dp(10), dp(8));
        logView = text("", 11, DIM, false); logView.setTypeface(Typeface.MONOSPACE); logView.setTextIsSelectable(true);
        logScroll.addView(logView);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.MATCH_PARENT, 1.1f);
        lp.setMargins(dp(18), 0, 0, 0);
        root.addView(logScroll, lp);
        return root;
    }

    String versionName() {
        try { return getPackageManager().getPackageInfo(getPackageName(), 0).versionName; } catch (Exception e) { return "?"; }
    }

    static boolean filesOk() { return Build.VERSION.SDK_INT < 30 || Environment.isExternalStorageManager(); }

    void askFiles() {
        try { startActivity(new Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, Uri.parse("package:" + getPackageName()))); }
        catch (Exception e) { startActivity(new Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION)); }
    }

    /** the status line, the buttons and the game list, from what's on the phone now */
    void refresh() {
        runOnUiThread(() -> {
            filesButton.setVisibility(filesOk() ? View.GONE : View.VISIBLE);
            buildButton.setEnabled(!busy && filesOk()); buildButton.setAlpha(buildButton.isEnabled() ? 1f : .4f);
            stopButton.setVisibility(busy ? View.VISIBLE : View.GONE);
            if (!busy) {
                if (!filesOk()) status.setText("Encore reads your firmware file and games from Documents/Encore/Import. Allow it to see your files first.");
                else status.setText("Put your PS Vita firmware update file (PSVUPDAT.PUP) and your games (a game folder copied from your Vita, "
                                    + "or a PKG with its licence file) in Documents/Encore/Import, then tap Build. The first build of a game "
                                    + "takes a while: keep Encore open and your phone charging.");
            }
            games.removeAllViews();
            for (String t : libraryTitles()) games.addView(gameRow(t));
            if (games.getChildCount() == 0) games.addView(text("None yet.", 14, DIM, false));
        });
    }

    View gameRow(String t) {
        LinearLayout row = new LinearLayout(this); row.setOrientation(LinearLayout.HORIZONTAL); row.setGravity(Gravity.CENTER_VERTICAL);
        GradientDrawable g = new GradientDrawable(); g.setColor(CARD); g.setCornerRadius(dp(10)); row.setBackground(g);
        row.setPadding(dp(14), dp(10), dp(10), dp(10));
        LinearLayout.LayoutParams rp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        rp.setMargins(0, 0, 0, dp(8)); row.setLayoutParams(rp);
        LinearLayout names = new LinearLayout(this); names.setOrientation(LinearLayout.VERTICAL);
        names.addView(text(name(t), 15, TEXT, true));
        boolean built = built(t);
        names.addView(text(t + " · " + (built ? "ready to play" : hasPack(t) ? "needs building" : "no game pack for this release"), 12, DIM, false));
        row.addView(names, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        if (built) row.addView(button("Play", v -> play(t)));
        if (hasPack(t)) {
            Button rb = button(built ? "Rebuild" : "Build", v -> start(() -> buildTitle(t)));
            rb.setEnabled(!busy); rb.setAlpha(busy ? .4f : 1f);
            row.addView(rb);
        }
        return row;
    }

    static String name(String t) { for (String[] n : NAMES) if (n[0].equals(t)) return n[1]; return t; }

    // ---- the library

    File decrypted() { return new File(tools.library, "decrypted"); }
    File out(String t) { return new File(new File(decrypted(), t), "recomp"); }
    File program(String t) { return new File(out(t), "port_android/libmain.so"); }
    boolean hasPack(String t) { return new File(tools.tools, "encore/packs/" + t + "/pack.toml").isFile() || !tools.ready(); }

    boolean built(String t) {
        try {
            return program(t).isFile() && new File(out(t), "launch.ini").isFile()
                && Tools.readText(new File(out(t), ".built_version")).equals(tools.version());
        } catch (IOException e) { return false; }
    }

    List<String> libraryTitles() {
        List<String> r = new ArrayList<>();
        File[] k = decrypted().listFiles();
        if (k != null) for (File f : k) if (f.getName().matches("[A-Z]{4}[0-9]{5}") && new File(f, "app0").isDirectory()) r.add(f.getName());
        java.util.Collections.sort(r);
        return r;
    }

    // ---- the work

    void say(String s) {
        String stamped = new SimpleDateFormat("HH:mm:ss", Locale.US).format(new Date()) + " " + s;
        if (logOut != null) logOut.println(stamped);
        runOnUiThread(() -> {
            lines.add(s); while (lines.size() > 400) lines.removeFirst();
            logView.setText(TextUtils.join("\n", lines));
            logScroll.post(() -> logScroll.fullScroll(View.FOCUS_DOWN));
        });
    }

    void state(String s) { say(s); runOnUiThread(() -> status.setText(s)); }

    interface Job { void run() throws Exception; }

    void start(Job j) {
        if (busy) return;
        busy = true; tools.reset();
        runOnUiThread(() -> getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON));
        refresh();
        work.execute(() -> {
            try {
                if (!tools.ready()) tools.install(this::say);
                j.run();
            } catch (InterruptedException e) {
                state("Stopped.");
            } catch (Exception e) {
                state("Stopped: " + e.getMessage());
            } finally {
                busy = false;
                runOnUiThread(() -> getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON));
                refresh();
            }
        });
    }

    /** the test hooks (adb shell am start ... --es auto build|play --es title <id>) */
    void prepare(Intent i) {
        String auto = i.getStringExtra("auto"), t = i.getStringExtra("title");
        if (auto == null) { if (!tools.ready()) start(() -> state("Ready.")); return; }
        i.removeExtra("auto");
        if ("build".equals(auto)) start(this::scanAndBuild);
        else if ("rebuild".equals(auto) && t != null) start(() -> buildTitle(t));
        else if ("play".equals(auto) && t != null) play(t);
        else if ("tools".equals(auto)) start(() -> state("Tools ready: " + tools.version()));
    }

    void step(String what, String... args) throws Exception {
        int rc = tools.vitarecomp(this::say, args);
        if (rc != 0) throw new IOException(what + " didn't finish (" + rc + "): the log on the right says why");
    }

    void scanAndBuild() throws Exception {
        File imp = Tools.importDir();
        if (!imp.isDirectory() && !imp.mkdirs()) throw new IOException("can't make " + imp);
        state("Looking in Documents/Encore/Import…");
        File rows = new File(tools.cache, "scan.tsv");
        step("Looking for your files", "scan", imp.getAbsolutePath(), "--import-licences", "--out", rows.getAbsolutePath());
        Set<String> todo = new LinkedHashSet<>();
        List<String[]> found = new ArrayList<>();
        for (String l : Files.readAllLines(rows.toPath(), StandardCharsets.UTF_8)) { String[] r = l.split("\t", -1); if (r.length >= 8) found.add(r); }
        boolean haveFirmware = hasFirmware();
        for (String[] r : found) {
            if (!r[0].equals("firmware")) continue;
            if (r[4].equals("installed") || haveFirmware) { say("Firmware " + r[3] + ": already added"); haveFirmware = true; continue; }
            state("Adding the firmware (" + r[3] + ")…");
            step("Adding the firmware", "firmware", r[7]);
            haveFirmware = true;
        }
        if (!haveFirmware) { state("No firmware yet: put PSVUPDAT.PUP (the PS Vita system software update file, from Sony's site) in Documents/Encore/Import, then tap Build."); return; }
        for (String[] r : found) {
            String kind = r[0], t = r[2], st = r[4], lic = r[5], name = r[6], path = r[7], licFile = r.length > 8 ? r[8] : "";
            if (!kind.equals("game") && !kind.equals("update")) continue;
            if (st.equals("added")) { todo.add(t); continue; }
            if (st.equals("nopack") || st.equals("unsupported") || st.equals("otherregion")) {
                say(name + " (" + t + " " + r[3] + "): Encore doesn't play this release" + (r.length > 10 && !r[10].isEmpty() ? " — " + r[10] : ""));
                continue;
            }
            if (lic.equals("no") || lic.equals("rif")) { say(name + " (" + t + "): no licence for it here — put its work.bin or .rif beside it"); continue; }
            state("Adding " + name + " (" + t + ", " + kind + " " + r[3] + ")…");
            List<String> a = new ArrayList<>(java.util.Arrays.asList("add", path, "--no-build"));
            if (lic.equals("file") && !licFile.isEmpty()) { a.add("--license"); a.add(licFile); }
            step("Adding " + name, a.toArray(new String[0]));
            todo.add(t);
        }
        for (String t : libraryTitles()) if (!built(t)) todo.add(t);
        int n = 0;
        for (String t : todo) if (hasPack(t) && !built(t)) { buildTitle(t); n++; }
        state(n == 0 ? (libraryTitles().isEmpty() ? "No games found in Documents/Encore/Import." : "Everything is built.")
                     : "Done: " + n + (n == 1 ? " game" : " games") + " built.");
    }

    boolean hasFirmware() {
        File[] k = new File(tools.library, "firmware").listFiles();
        if (k != null) for (File f : k) if (f.isDirectory() && !f.getName().startsWith(".")) return true;
        return false;
    }

    void buildTitle(String t) throws Exception {
        long t0 = System.currentTimeMillis();
        String n = name(t);
        state(n + ": importing…");          step("Importing " + n, "import", t);
        state(n + ": finding its code…");   step("Analysing " + n, "analyze", t);
        state(n + ": recompiling…");        step("Recompiling " + n, "recompile", t);
        state(n + ": building for this phone (" + Tools.jobs() + " at a time; this is the long part)…");
        step("Building " + n, "port", t, "device");
        state(n + " is ready to play (built in " + ((System.currentTimeMillis() - t0) / 60000) + " min).");
    }

    void play(String t) {
        if (!built(t)) { state(name(t) + " isn't built yet."); return; }
        startActivity(new Intent(this, GameActivity.class).putExtra("title", t).putExtra("data", out(t).getAbsolutePath())
                      .putExtra("program", program(t).getAbsolutePath()));
    }
}
