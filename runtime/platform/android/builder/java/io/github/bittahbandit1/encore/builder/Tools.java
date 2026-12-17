package io.github.bittahbandit1.encore.builder;

import android.content.Context;
import android.os.Environment;
import android.system.Os;

import java.io.BufferedInputStream;
import java.io.BufferedReader;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Map;
import java.util.concurrent.TimeUnit;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

/** Where everything lives on the phone, the tools unpacked from the APK, and the pipeline's commands run. */
final class Tools {
    interface Line { void line(String s); }

    final Context ctx;
    final File files, tools, bin, library, cache, nativeDir;
    private volatile Process running;
    private volatile boolean cancelled;

    Tools(Context c) {
        ctx = c;
        files = c.getFilesDir();
        tools = new File(files, "tools");
        bin = new File(files, "bin");
        library = new File(files, "library");
        cache = c.getCacheDir();
        nativeDir = new File(c.getApplicationInfo().nativeLibraryDir);
    }

    /** Documents/Encore/Import: where the player puts their firmware file and games */
    static File importDir() { return new File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOCUMENTS), "Encore/Import"); }

    /** the builder's log, where adb and a file manager can reach it */
    File logFile() {
        File d = ctx.getExternalFilesDir(null);
        if (d == null) d = files;
        return new File(d, "builder.log");
    }

    String assetText(String name) throws IOException {
        try (InputStream in = ctx.getAssets().open(name)) {
            return new String(readAll(in), StandardCharsets.UTF_8).trim();
        }
    }

    static byte[] readAll(InputStream in) throws IOException {
        java.io.ByteArrayOutputStream o = new java.io.ByteArrayOutputStream();
        byte[] b = new byte[65536]; int n;
        while ((n = in.read(b)) > 0) o.write(b, 0, n);
        return o.toByteArray();
    }

    /** the tools in assets/tools.zip, unpacked once per APK version (a staging folder renamed into place: whole or not at all) */
    boolean ready() {
        try { return assetText("tools-id.txt").equals(readText(new File(tools, ".id"))) && links(); }
        catch (IOException e) { return false; }
    }

    void install(Line out) throws IOException {
        String id = assetText("tools-id.txt");
        File stage = new File(files, "tools.new");
        deleteTree(stage);
        if (!stage.mkdirs()) throw new IOException("can't make " + stage);
        out.line("Unpacking the build tools (once per update)…");
        long n = 0;
        try (ZipInputStream z = new ZipInputStream(new BufferedInputStream(ctx.getAssets().open("tools.zip"), 1 << 20))) {
            ZipEntry e; byte[] b = new byte[1 << 16];
            while ((e = z.getNextEntry()) != null) {
                String name = e.getName();
                if (name.startsWith("/") || Arrays.asList(name.split("/")).contains("..")) throw new IOException("bad path in tools.zip: " + name);
                File f = new File(stage, name);
                if (e.isDirectory()) { f.mkdirs(); continue; }
                f.getParentFile().mkdirs();
                try (OutputStream o = new FileOutputStream(f)) { int k; while ((k = z.read(b)) > 0) o.write(b, 0, k); }
                if (++n % 2000 == 0) out.line("  " + n + " files");
            }
        }
        writeText(new File(stage, ".id"), id);
        deleteTree(tools);
        if (!stage.renameTo(tools)) throw new IOException("can't move the tools into place");
        makeLinks();
        out.line("Build tools ready (" + n + " files).");
    }

    private static final String[][] LINKS = {
        {"python3", "libencore-python.so"}, {"clang", "libencore-clang.so"}, {"clang++", "libencore-clang.so"}, {"ld.lld", "libencore-lld.so"}};

    private boolean links() {
        for (String[] l : LINKS) if (!new File(bin, l[0]).exists()) return false;
        return true;
    }

    /** the programs by the names they take their mode from (clang++ is C++, ld.lld is the ELF linker), pointing into the
     *  APK's library folder: the only place Android lets an app start a program from */
    void makeLinks() throws IOException {
        bin.mkdirs();
        for (String[] l : LINKS) {
            File f = new File(bin, l[0]);
            f.delete();
            try { Os.symlink(new File(nativeDir, l[1]).getAbsolutePath(), f.getAbsolutePath()); }
            catch (Exception e) { throw new IOException("can't link " + f + ": " + e.getMessage()); }
        }
    }

    File python() { return new File(bin, "python3"); }
    File vitarecomp() { return new File(tools, "encore/pipeline/vitarecomp.py"); }
    String version() { try { return readText(new File(tools, "encore/version.txt")); } catch (IOException e) { return ""; } }

    /** the build's processes: as many as memory allows (about 1.5 GB each for the biggest generated files), at most one per core */
    static int jobs() {
        long avail = 0;
        try (BufferedReader r = new BufferedReader(new java.io.FileReader("/proc/meminfo"))) {
            String l;
            while ((l = r.readLine()) != null) if (l.startsWith("MemAvailable:")) avail = Long.parseLong(l.replaceAll("[^0-9]", "")) / 1024;
        } catch (IOException | NumberFormatException ignored) {}
        int byMem = (int) Math.max(1, avail / 1536);
        return Math.max(1, Math.min(byMem, Runtime.getRuntime().availableProcessors()));
    }

    void env(Map<String, String> e) {
        String t = tools.getAbsolutePath();
        File[] py = new File(t, "python/lib").listFiles();
        e.put("PYTHONHOME", t + "/python");
        e.put("PYTHONPYCACHEPREFIX", new File(cache, "pyc").getAbsolutePath());
        e.put("PYTHONUTF8", "1");
        e.put("LD_LIBRARY_PATH", nativeDir.getAbsolutePath());
        e.put("HOME", files.getAbsolutePath());
        e.put("TMPDIR", cache.getAbsolutePath());
        e.put("PATH", bin.getAbsolutePath() + ":/system/bin");
        e.put("ATIV_DUMP", library.getAbsolutePath());
        e.put("ATIV_PREFS", new File(files, "prefs").getAbsolutePath());
        e.put("TARGET", "android");
        e.put("ATIV_ANDROID_ON_DEVICE", "1");
        e.put("ATIV_ANDROID_TOOLCHAIN", t + "/android");
        e.put("CC", new File(bin, "clang").getAbsolutePath());
        e.put("CXX", new File(bin, "clang++").getAbsolutePath());
        e.put("ATIV_ANDROID_TARGET_FLAGS", "--target=aarch64-linux-android29 --sysroot=" + t + "/sysroot -resource-dir " + t + "/clang"
              + " --ld-path=" + new File(bin, "ld.lld").getAbsolutePath() + " -Wno-unused-command-line-argument");
        e.put("JOBS", String.valueOf(jobs()));
        e.put("LC_ALL", "C");
        e.remove("LD_PRELOAD");
    }

    /** one pipeline command: vitarecomp.py <args>; its output a line at a time; its exit status */
    int vitarecomp(Line out, String... args) throws IOException, InterruptedException {
        List<String> argv = new ArrayList<>();
        argv.add(python().getAbsolutePath()); argv.add(vitarecomp().getAbsolutePath());
        argv.addAll(Arrays.asList(args));
        return run(argv, out);
    }

    int run(List<String> argv, Line out) throws IOException, InterruptedException {
        if (cancelled) throw new InterruptedException("cancelled");
        ProcessBuilder pb = new ProcessBuilder(argv);
        pb.directory(files);
        pb.redirectErrorStream(true);
        env(pb.environment());
        out.line("$ " + String.join(" ", argv.subList(1, argv.size())).replace(tools.getAbsolutePath() + "/", ""));
        Process p = pb.start();
        running = p;
        try (BufferedReader r = new BufferedReader(new InputStreamReader(p.getInputStream(), StandardCharsets.UTF_8))) {
            String l;
            while ((l = r.readLine()) != null) out.line(l);
        }
        p.waitFor();
        running = null;
        if (cancelled) throw new InterruptedException("cancelled");
        return p.exitValue();
    }

    void cancel() {
        cancelled = true;
        Process p = running;
        if (p != null) p.destroyForcibly();
    }

    void reset() { cancelled = false; }

    static String readText(File f) throws IOException {
        try (InputStream in = new java.io.FileInputStream(f)) { return new String(readAll(in), StandardCharsets.UTF_8).trim(); }
    }

    static void writeText(File f, String s) throws IOException {
        try (OutputStream o = new FileOutputStream(f)) { o.write(s.getBytes(StandardCharsets.UTF_8)); }
    }

    /** a folder and what's in it; a link is removed, never followed (the library's fs/app0 is one) */
    static void deleteTree(File f) {
        if (f == null) return;
        java.nio.file.Path p = f.toPath();
        if (!java.nio.file.Files.exists(p, java.nio.file.LinkOption.NOFOLLOW_LINKS)) return;
        if (java.nio.file.Files.isDirectory(p, java.nio.file.LinkOption.NOFOLLOW_LINKS)) {
            File[] k = f.listFiles(); if (k != null) for (File c : k) deleteTree(c);
        }
        f.delete();
    }

    static long freeBytes(File f) { return f.getUsableSpace(); }

    static void sleepQuietly(long ms) { try { TimeUnit.MILLISECONDS.sleep(ms); } catch (InterruptedException ignored) {} }
}
