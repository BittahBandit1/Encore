/* A phone's or handheld's start (TARGET=android | ios, runtime/build.py): SDL_main, which finds the game's files, sets up
 * the folder the game writes in and calls main.c's main (recomp_main here) as `vitarecomp run` would have.
 *
 * pipeline/port.py puts a game in two parts:
 *   the data folder   launch.ini, game.img and its modules' images, shaders.txt, fs/app0 (the game's own files) and any
 *                     other read-only device the copy has (fs/addcont0: its add-ons). Read only.
 *   the work folder   the game's current directory: settings.ini, its saves (fs/ux0, savedata...), shader caches,
 *                     session.log. fs/<device> links to the data folder's for each device it has.
 * iOS: the data folder is in the app (<app>/game), unless Documents/game has a launch.ini (a copy put there in Files or
 * Finder, for an app built without one); the work folder is Documents/<title> -- the Files app shows it, saves and logs
 * included.
 * Android: both are Documents/Encore/<title> on the shared storage -- the port's data folder copied there (USB file
 * transfer or adb push), the game writes beside it (saves, settings, session.log): the player's own folder, kept when the
 * app is uninstalled. Reading files something else put there takes "All files access" (Android 11+; Android 10: the
 * storage permission): asked for at the start when it's missing. A copy already in the app's private folder
 * (Android/data/<package>/files: where ports went before) is used as it is until there's one in Documents.
 *
 * launch.ini, one setting a line:
 *   title=PCSE01274            the title id (RECOMP_TITLE)
 *   name=...                   the game's name (RECOMP_GAME_NAME: the window's, the overlay's)
 *   image=game.img             the program's image, entry=<hex> its module_start
 *   modules=mod_a.img,...      the modules loaded with it (RECOMP_MODULES)
 *   env=KEY=VALUE              its RUN_ENV and the run's fixed settings, one per line (the environment wins where it's set)
 */
#ifdef RECOMP_MOBILE
#include <SDL3/SDL.h>
#include <SDL3/SDL_main.h>
#include <errno.h>
#include <stdarg.h>
#include <dirent.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#ifdef __APPLE__
#include <os/log.h>
#include <pthread.h>
#endif

int recomp_main(int argc, char **argv);

#ifdef __APPLE__
/* iOS: the log goes to session.log and, a line at a time, to the system log as well (subsystem io.github.bittahbandit1.encore,
 * category "session") -- a computer reads it over USB (pipeline/ios_device.py syslog) where it can't open the app's folder: an
 * app TrollStore installed isn't one Finder's file sharing finds */
static int tee_fd = -1;
static void *tee_thread(void *arg) {
	FILE *file = arg; os_log_t lg = os_log_create("io.github.bittahbandit1.encore", "session");
	static char buf[8192]; size_t have = 0;
	for (;;) {
		ssize_t n = read(tee_fd, buf + have, sizeof buf - 1 - have);
		if (n <= 0) break;
		if (file) { fwrite(buf + have, 1, (size_t)n, file); fflush(file); }
		have += (size_t)n;
		char *start = buf, *nl;
		while ((nl = memchr(start, '\n', have - (size_t)(start - buf)))) {
			*nl = 0; os_log(lg, "%{public}s", start); start = nl + 1;
		}
		size_t rest = have - (size_t)(start - buf);
		if (rest == sizeof buf - 1) { buf[rest] = 0; os_log(lg, "%{public}s", buf); rest = 0; }   /* (a line longer than the buffer: as it is) */
		memmove(buf, start, rest); have = rest;
	}
	return 0;
}
static void log_tee(void) {
	int p[2]; if (pipe(p)) return;
	FILE *file = fopen("session.log", "w");
	fflush(stderr); dup2(p[1], 2); close(p[1]); tee_fd = p[0];
	pthread_t t; pthread_create(&t, 0, tee_thread, file); pthread_detach(t);
}
#endif

static char data_dir[1024], work_dir[1024];

static int exists(const char *p) { struct stat st; return stat(p, &st) == 0; }
static void mkdirs(const char *p) {
	char b[1024]; snprintf(b, sizeof b, "%s", p);
	for (char *q = b + 1; *q; q++) if (*q == '/') { *q = 0; mkdir(b, 0755); *q = '/'; }
	mkdir(b, 0755);
}
static void strip_slash(char *p) { size_t n = strlen(p); while (n > 1 && p[n - 1] == '/') p[--n] = 0; }

/* a message the player can read when the game can't start (no data folder): SDL's box, and the log */
static int fail(const char *fmt, ...) {
	char msg[2048]; va_list ap; va_start(ap, fmt); vsnprintf(msg, sizeof msg, fmt, ap); va_end(ap);
	fprintf(stderr, "encore: %s\n", msg);
	SDL_ShowSimpleMessageBox(SDL_MESSAGEBOX_ERROR, "Encore", msg, NULL);
	return 1;
}

#ifdef __ANDROID__
#include <jni.h>
/* the shared Documents folder (Environment.getExternalStoragePublicDirectory(DIRECTORY_DOCUMENTS)) */
static void android_documents(char *out, size_t n) {
	snprintf(out, n, "/storage/emulated/0/Documents");
	JNIEnv *env = (JNIEnv *)SDL_GetAndroidJNIEnv(); if (!env) return;
	jclass envc = (*env)->FindClass(env, "android/os/Environment");
	jfieldID fid = envc ? (*env)->GetStaticFieldID(env, envc, "DIRECTORY_DOCUMENTS", "Ljava/lang/String;") : 0;
	jmethodID mid = envc ? (*env)->GetStaticMethodID(env, envc, "getExternalStoragePublicDirectory", "(Ljava/lang/String;)Ljava/io/File;") : 0;
	if (fid && mid) {
		jobject dirn = (*env)->GetStaticObjectField(env, envc, fid), file = (*env)->CallStaticObjectMethod(env, envc, mid, dirn);
		jclass fc = file ? (*env)->GetObjectClass(env, file) : 0;
		jmethodID gp = fc ? (*env)->GetMethodID(env, fc, "getAbsolutePath", "()Ljava/lang/String;") : 0;
		jstring js = gp ? (jstring)(*env)->CallObjectMethod(env, file, gp) : 0;
		if (js) { const char *c = (*env)->GetStringUTFChars(env, js, 0); if (c && *c) snprintf(out, n, "%s", c); if (c) (*env)->ReleaseStringUTFChars(env, js, c); }
	}
	if ((*env)->ExceptionCheck(env)) (*env)->ExceptionClear(env);
}
static int android_api(void) { return SDL_GetAndroidSDKVersion(); }
/* "All files access" (Android 11+: Environment.isExternalStorageManager); Android 10 and before: the storage permission */
static int android_files_ok(void) {
	if (android_api() < 30) return 0;   /* (Android 10: known only by asking -- android_ask_files, which answers at once when it's granted) */
	JNIEnv *env = (JNIEnv *)SDL_GetAndroidJNIEnv(); if (!env) return 0;
	jclass envc = (*env)->FindClass(env, "android/os/Environment");
	jmethodID m = envc ? (*env)->GetStaticMethodID(env, envc, "isExternalStorageManager", "()Z") : 0;
	int ok = m ? (*env)->CallStaticBooleanMethod(env, envc, m) : 0;
	if ((*env)->ExceptionCheck(env)) { (*env)->ExceptionClear(env); ok = 0; }
	return ok;
}
static SDL_AtomicInt perm_answer;   /* 0 waiting, 1 granted, 2 denied */
static void SDLCALL perm_cb(void *ud, const char *perm, bool granted) { (void)ud; (void)perm; SDL_SetAtomicInt(&perm_answer, granted ? 1 : 2); }
/* asks for it: Android 11+ opens the setting's page for this app (Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION) and
 * waits for the player to come back with it on; Android 10 asks for WRITE_EXTERNAL_STORAGE the usual way */
static int android_ask_files(void) {
	if (android_api() < 30) {
		SDL_SetAtomicInt(&perm_answer, 0);
		if (!SDL_RequestAndroidPermission("android.permission.WRITE_EXTERNAL_STORAGE", perm_cb, NULL)) return 0;
		while (!SDL_GetAtomicInt(&perm_answer)) { SDL_PumpEvents(); SDL_Delay(50); }
		return SDL_GetAtomicInt(&perm_answer) == 1;
	}
	if (android_files_ok()) return 1;
	SDL_ShowSimpleMessageBox(SDL_MESSAGEBOX_INFORMATION, "Encore",
	                         "Encore keeps the game in your Documents folder (Documents/Encore), where you can copy it in and back up "
	                         "your saves. To read it, Android needs you to allow \"All files access\" for Encore on the next screen, "
	                         "then come back.", NULL);
	JNIEnv *env = (JNIEnv *)SDL_GetAndroidJNIEnv(); jobject act = (jobject)SDL_GetAndroidActivity();
	if (env && act) {
		jclass ctx = (*env)->GetObjectClass(env, act);
		jstring pkg = (jstring)(*env)->CallObjectMethod(env, act, (*env)->GetMethodID(env, ctx, "getPackageName", "()Ljava/lang/String;"));
		const char *pc = (*env)->GetStringUTFChars(env, pkg, 0); char uri[300]; snprintf(uri, sizeof uri, "package:%s", pc); (*env)->ReleaseStringUTFChars(env, pkg, pc);
		jclass uric = (*env)->FindClass(env, "android/net/Uri");
		jobject u = (*env)->CallStaticObjectMethod(env, uric, (*env)->GetStaticMethodID(env, uric, "parse", "(Ljava/lang/String;)Landroid/net/Uri;"), (*env)->NewStringUTF(env, uri));
		jclass ic = (*env)->FindClass(env, "android/content/Intent");
		jobject it = (*env)->NewObject(env, ic, (*env)->GetMethodID(env, ic, "<init>", "(Ljava/lang/String;Landroid/net/Uri;)V"),
		                               (*env)->NewStringUTF(env, "android.settings.MANAGE_APP_ALL_FILES_ACCESS_PERMISSION"), u);
		(*env)->CallVoidMethod(env, act, (*env)->GetMethodID(env, ctx, "startActivity", "(Landroid/content/Intent;)V"), it);
		if ((*env)->ExceptionCheck(env)) {   /* (a phone without that page: the list of all apps' access) */
			(*env)->ExceptionClear(env);
			jobject it2 = (*env)->NewObject(env, ic, (*env)->GetMethodID(env, ic, "<init>", "(Ljava/lang/String;)V"),
			                                (*env)->NewStringUTF(env, "android.settings.MANAGE_ALL_FILES_ACCESS_PERMISSION"));
			(*env)->CallVoidMethod(env, act, (*env)->GetMethodID(env, ctx, "startActivity", "(Landroid/content/Intent;)V"), it2);
			if ((*env)->ExceptionCheck(env)) (*env)->ExceptionClear(env);
		}
		(*env)->DeleteLocalRef(env, act);
	}
	for (int i = 0; i < 20 * 60 * 10 && !android_files_ok(); i++) { SDL_PumpEvents(); SDL_Delay(100); }   /* (up to 10 minutes) */
	return android_files_ok();
}
/* the title from the package (io.github.bittahbandit1.encore.<title, lower case>) in the private folder's path */
static void android_title(const char *ext, char *out, size_t n) {
	out[0] = 0;
	const char *a = ext ? strstr(ext, "/Android/data/") : 0; if (!a) return;
	a += strlen("/Android/data/"); const char *e = strchr(a, '/'); if (!e) e = a + strlen(a);
	const char *dot = a; for (const char *q = a; q < e; q++) if (*q == '.') dot = q + 1;
	size_t k = 0; for (const char *q = dot; q < e && k + 1 < n; q++) out[k++] = (char)(*q >= 'a' && *q <= 'z' ? *q - 32 : *q);
	out[k] = 0;
}
#endif

static int find_dirs(void) {
#ifdef __ANDROID__
	/* the Android builder app's game: built on the phone and played where it was built (its folder in the app's own
	 * storage, launch.ini there), named by the app before SDL starts */
	const char *built = getenv("ENCORE_DATA_DIR");
	if (built && built[0]) {
		snprintf(data_dir, sizeof data_dir, "%s", built); snprintf(work_dir, sizeof work_dir, "%s", built);
		strip_slash(data_dir); strip_slash(work_dir);
		return 0;
	}
	const char *ext = SDL_GetAndroidExternalStoragePath();
	char p[1200], t[64], docs[900];
	android_title(ext, t, sizeof t); android_documents(docs, sizeof docs);
	/* where ports went before (the app's private folder, or its internal one): used as it is while Documents has no copy */
	const char *priv[2] = { ext, SDL_GetAndroidInternalStoragePath() };
	snprintf(data_dir, sizeof data_dir, "%s/Encore/%s", docs, t[0] ? t : "game"); snprintf(work_dir, sizeof work_dir, "%s", data_dir);
	int have_docs = android_files_ok() && (snprintf(p, sizeof p, "%s/launch.ini", data_dir), exists(p));
	if (!have_docs) for (int i = 0; i < 2; i++) {
		if (!priv[i]) continue;
		snprintf(p, sizeof p, "%s/launch.ini", priv[i]);
		if (exists(p)) { snprintf(data_dir, sizeof data_dir, "%s", priv[i]); snprintf(work_dir, sizeof work_dir, "%s", priv[i]); strip_slash(data_dir); strip_slash(work_dir); return 0; }
	}
	if (!android_files_ok() && !android_ask_files())
		return fail("Encore can't read your Documents folder without \"All files access\". Allow it in Settings > Apps > %s > "
		            "All files access (or Special app access), then open the app again.",
		            SDL_GetAppMetadataProperty(SDL_PROP_APP_METADATA_NAME_STRING) ? SDL_GetAppMetadataProperty(SDL_PROP_APP_METADATA_NAME_STRING) : "Encore");
	mkdirs(data_dir);
#else
	const char *docs = SDL_GetUserFolder(SDL_FOLDER_DOCUMENTS), *base = SDL_GetBasePath();
	if (!docs) return fail("iOS gave no Documents folder (%s).", SDL_GetError());
	char p[1200];
	snprintf(p, sizeof p, "%sgame/launch.ini", docs);
	if (exists(p)) snprintf(data_dir, sizeof data_dir, "%sgame", docs);
	else snprintf(data_dir, sizeof data_dir, "%sgame", base ? base : "./");
	snprintf(work_dir, sizeof work_dir, "%s", docs);   /* (the title's own folder under it: below, once launch.ini names it) */
#endif
	strip_slash(data_dir); strip_slash(work_dir);
	return 0;
}

/* fs/<device> in the work folder for each of the data folder's devices (app0, addcont0): a link, made again every start (an
 * iOS app's folder moves with each install); one the game made itself (a real folder: its saves) is left alone */
static void link_devices(void) {
	char fs[1200], dfs[1200]; snprintf(fs, sizeof fs, "%s/fs", work_dir); snprintf(dfs, sizeof dfs, "%s/fs", data_dir);
	mkdirs(fs);
	if (!strcmp(fs, dfs)) return;
	DIR *d = opendir(dfs); if (!d) return;
	struct dirent *e;
	while ((e = readdir(d))) {
		if (e->d_name[0] == '.') continue;
		char link[1400], target[1400]; snprintf(link, sizeof link, "%s/%s", fs, e->d_name); snprintf(target, sizeof target, "%s/%s", dfs, e->d_name);
		struct stat st;
		if (lstat(link, &st) == 0) { if (!S_ISLNK(st.st_mode)) continue; unlink(link); }
		if (symlink(target, link)) fprintf(stderr, "encore: fs/%s: can't link to %s (%s)\n", e->d_name, target, strerror(errno));
	}
	closedir(d);
}

int main(int argc, char **argv) {
	(void)argc;
	SDL_SetHint(SDL_HINT_ORIENTATIONS, "LandscapeLeft LandscapeRight");
	SDL_SetHint(SDL_HINT_IOS_HIDE_HOME_INDICATOR, "2");
	if (find_dirs()) return 1;
	char ini[1200]; snprintf(ini, sizeof ini, "%s/launch.ini", data_dir);
	FILE *f = fopen(ini, "r");
	if (!f) {
#ifdef __ANDROID__
		return fail("The game's files aren't here yet. Copy what's in the data folder Encore made for this game (launch.ini and "
		            "the rest) into:\n\n%s\n\nwith USB file transfer or adb push, then open the app again.", work_dir);
#else
		return fail("This app has no game in it. Put the folder Encore made for the game (the one with launch.ini in it) in "
		            "Files > On My iPhone > %s, named game, then open the app again.", SDL_GetAppMetadataProperty(SDL_PROP_APP_METADATA_NAME_STRING) ? SDL_GetAppMetadataProperty(SDL_PROP_APP_METADATA_NAME_STRING) : "Encore");
#endif
	}
	char title[64] = "", name[256] = "", image[256] = "game.img", entry[32] = "", modules[2048] = "", line[4096];
	static char envs[64][1024]; int nenv = 0;
	while (fgets(line, sizeof line, f)) {
		line[strcspn(line, "\r\n")] = 0;
		char *eq = strchr(line, '='); if (!eq || line[0] == '#') continue;
		*eq = 0; const char *k = line, *v = eq + 1;
		if (!strcmp(k, "title")) snprintf(title, sizeof title, "%s", v);
		else if (!strcmp(k, "name")) snprintf(name, sizeof name, "%s", v);
		else if (!strcmp(k, "image")) snprintf(image, sizeof image, "%s", v);
		else if (!strcmp(k, "entry")) snprintf(entry, sizeof entry, "%s", v);
		else if (!strcmp(k, "modules")) snprintf(modules, sizeof modules, "%s", v);
		else if (!strcmp(k, "env") && nenv < 64) snprintf(envs[nenv++], sizeof envs[0], "%s", v);
	}
	fclose(f);
	if (!entry[0]) return fail("%s has no entry= line: make the port again.", ini);
#ifndef __ANDROID__
	if (title[0]) { size_t n = strlen(work_dir); snprintf(work_dir + n, sizeof work_dir - n, "/%s", title); }
#endif
	mkdirs(work_dir);
	if (chdir(work_dir)) return fail("can't use %s (%s)", work_dir, strerror(errno));
	/* the session's log where the player can get at it (the Files app; adb pull), the one before kept */
	rename("session.log", "session.prev.log");
#ifdef __APPLE__
	log_tee();
#else
	if (!freopen("session.log", "w", stderr)) fprintf(stderr, "encore: no session.log (%s)\n", strerror(errno));
#endif
	setvbuf(stderr, NULL, _IOLBF, 0);
	fprintf(stderr, "encore: %s (%s), data %s, work %s\n", name, title, data_dir, work_dir);
	link_devices();
	{	/* launch_env.txt in the work folder, KEY=VALUE a line: this launch's extra settings, set from a computer (port_device.py
		 * env: a test's scripted input, a frame rate) -- over launch.ini's and the app's own */
		FILE *ef = fopen("launch_env.txt", "r");
		if (ef) {
			static char line[1 << 16];
			while (fgets(line, sizeof line, ef)) {
				size_t n = strlen(line); while (n && (line[n - 1] == '\n' || line[n - 1] == '\r')) line[--n] = 0;
				char *eq = strchr(line, '='); if (!eq || eq == line) continue;
				*eq = 0; setenv(line, eq + 1, 1);
				fprintf(stderr, "encore: launch_env.txt: %s (%zu characters)\n", line, strlen(eq + 1));
			}
			fclose(ef);
		}
	}
	for (int i = 0; i < nenv; i++) {
		char *eq = strchr(envs[i], '='); if (!eq) continue;
		*eq = 0; setenv(envs[i], eq + 1, 0); *eq = '=';
	}
	if (title[0]) setenv("RECOMP_TITLE", title, 0);
	if (name[0]) setenv("RECOMP_GAME_NAME", name, 0);
	/* the launcher's shared settings (main.c): the work folder's, on a phone there's no launcher */
	{ char p[1200]; snprintf(p, sizeof p, "%s/shared-settings.ini", work_dir); setenv("RECOMP_SETTINGS_SHARED", p, 0); }
	{ char p[1200]; snprintf(p, sizeof p, "%s/shaders.txt", data_dir); if (exists(p)) setenv("RECOMP_SHADER_RECIPES_SHIPPED", p, 0); }
	if (modules[0]) {   /* the module images, from the data folder */
		static char mods[8192]; size_t n = 0; char list[2048]; snprintf(list, sizeof list, "%s", modules);
		for (char *m = strtok(list, ","); m; m = strtok(0, ","))
			n += (size_t)snprintf(mods + n, sizeof mods - n, "%s%s/%s", n ? "," : "", data_dir, m);
		setenv("RECOMP_MODULES", mods, 1);
	}
	static char img[1400]; snprintf(img, sizeof img, "%s/%s", data_dir, image);
	char *av[] = { argv && argv[0] ? argv[0] : "encore", img, entry, "100000000000", NULL };
	return recomp_main(4, av);
}
#endif
