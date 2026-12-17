package io.github.bittahbandit1.encore.builder;

import android.os.Bundle;
import android.system.Os;

import org.libsdl.app.SDLActivity;

/** A game built on this phone, played in its own process (SDL's state is one per process): SDL loads the game's
 *  libmain.so from where the builder made it, and the runtime finds the game's folder through ENCORE_DATA_DIR
 *  (runtime/platform/mobile_main.c). */
public class GameActivity extends SDLActivity {
    String program;

    @Override protected void onCreate(Bundle b) {
        program = getIntent().getStringExtra("program");
        String data = getIntent().getStringExtra("data");
        try { if (data != null) Os.setenv("ENCORE_DATA_DIR", data, true); } catch (Exception ignored) {}
        super.onCreate(b);
    }

    /** only SDL from the APK: the game's library is loaded by SDL from its own path (getMainSharedObject) */
    @Override public String[] getLibraries() { return new String[] {"SDL3"}; }

    @Override public String getMainSharedObject() { return program; }

    @Override protected void onDestroy() {
        super.onDestroy();
        // (one game per process: the next starts clean)
        android.os.Process.killProcess(android.os.Process.myPid());
    }
}
