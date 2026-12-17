# Encore Builder (Android)

The Android download: an app with no game in it. It carries the tools a game build needs, made for the phone itself
(Python with the pipeline, Clang and LLD from Termux's packages, the NDK's sysroot, SDL3 and FFmpeg), and on the phone it
does what Encore does on a computer: decrypts the player's firmware file and games, recompiles each game and builds it,
then plays it. Nothing of a game ever leaves the device it was built on.

The player puts their files in `Documents/Encore/Import`: the PS Vita system software update file (`PSVUPDAT.PUP`) and
their games (a game folder copied from a Vita, or a PKG with its licence file beside it). The app's **Build** finds them,
adds them and builds every game it has a pack for. The library is in the app's own storage.

`pipeline/android_builder.py build` makes the APK on a Mac (or x86-64 Linux) with the Android toolchain
(`runtime/platform/android/setup-toolchain.sh`): `Encore Builds/android-builder/Encore-Builder-v<VERSION>-android.apk` (`VERSION` beside this file).
The Termux packages it bundles are pinned by SHA-256 in `termux-packages.json` (written by the first build, from
Termux's package index: delete it to move to newer packages).

How it runs on the phone:

- Programs can only be started from the APK's own library folder (Android 10+), so Python, Clang and LLD are there, named
  `libencore-python.so`, `libencore-clang.so`, `libencore-lld.so`, with the libraries they need; the app links them as
  `files/bin/python3`, `clang`, `clang++` and `ld.lld` (the names the programs take their mode from).
- Everything else (Python's standard library, the pipeline, the runtime's sources, the sysroot) is `assets/tools.zip`,
  unpacked into the app's files on first start and again after an update.
- A game is built with `runtime/build.py`'s Android target (`ATIV_ANDROID_ON_DEVICE=1`): `libmain.so` in the game's own
  folder, with `launch.ini` beside it. The game's activity (its own process) points SDL at that library and the
  runtime at that folder (`ENCORE_DATA_DIR`, `mobile_main.c`).
