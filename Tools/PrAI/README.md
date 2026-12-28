# WPE WebKit on ARMv7

The `prai/armv7` branch builds an experimental Linux ARM hard-float
backend for the PrAI readers. The Rust browser owns the UI and chooses
when to open the independent WPE session. Both readers use the same
glibc ABI in a private filesystem. Do not load the library directly
into Android's Bionic process or the Kindle's system linker.

The initial integration merged WebKit main into the unmodified
`wpewebkit-2.54.6` branch. The 2.55.2 development build requires ARMv7-A,
NEON, a matching runtime and a working process launcher. Upstream disables
the JIT and WebAssembly on this architecture. JavaScriptCore runs its
C++ interpreter. Check `Source/WTF/wtf/PlatformEnable.h` when updating.

## Build on macOS

Use a case-sensitive checkout if available. The following sparse checkout
omits most tests and unused ports. Use a full checkout for upstream tests.

```sh
git clone --branch prai/armv7 --depth 1 --filter=blob:none --sparse \
    https://github.com/DoanNguyenTrong/prai-webkit.git
cd prai-webkit
git sparse-checkout set --no-cone --stdin <<'END'
/CMakeLists.txt
/Source/
!/Source/ThirdParty/libwebrtc/
!/Source/ThirdParty/skia/resources/
!/Source/ThirdParty/skia/tests/
!/Source/ThirdParty/skia/docs/
!/Source/ThirdParty/skia/infra/
!/Source/ThirdParty/ANGLE/src/tests/
!/Source/WebKitLegacy/
/Tools/PrAI/
/Tools/*.cmake
/Tools/CMakeLists.txt
/Tools/Scripts/
/Tools/wpe/
/Tools/glib/
/Tools/TestWebKitAPI/wpe/
/Tools/TestWebKitAPI/glib/
/Tools/gtk/
/Tools/gstreamer/
/Tools/MiniBrowser/wpe/
END
```

Host tools include the Xcode command line tools, Python 3.11 or newer,
Ruby, Perl, CMake, Ninja, pkg-config, GLib resource tools, gperf, bsdtar,
curl, LLVM 22 and LLD. The Android NDK supplies a host LLD in this
example. Use an empty build directory outside the checkout. Allow room
for several GiB of intermediate files and host swap. Lower the worker
count if the host is under memory pressure.

```sh
set -eu
work=$(mktemp -d)
export LLVM_BIN=/opt/homebrew/opt/llvm@22/bin
export LLD="$HOME/Library/Android/sdk/ndk/27.2.12479018/toolchains/llvm/prebuilt/darwin-x86_64/bin/ld.lld"
export WEBKIT_NINJA_LINK_MAX=1
python3 -m venv "$work/venv"
. "$work/venv/bin/activate"
python3 -m pip install PyYAML Jinja2 Mako packaging ply
python3 -B Tools/PrAI/sdk.py "$work/root" --cache "$work/archives"
sh Tools/PrAI/configure.sh "$work/root" "$work/build"
ninja -C "$work/build" -j8 WebKit WPEInjectedBundle
```

The SDK builder verifies the SHA-256 of each archive against
`armhf.lock` before unpacking. It runs no target binaries or package
scripts. The development packages come from the signed Debian sid index.
The `libicu78` and `libdav1d7` pins match the original device runtime.
Debian mirrors rotate package versions. To reproduce an older build,
populate the cache with the exact locked archives as `PACKAGE.deb`.
Review package provenance and both device runtimes before changing pins.
Use a fresh build directory when moving the toolchain, source or SDK.

## Verify a candidate

Start with the reader's verified, flat ARMhf library directory. Keep
the original engine and injected bundle there. The staging command
writes a separate directory with two stripped libraries and SHA-256
checksums. It checks the ELF ABI, dependency names, versioned imports,
and entry points needed by the process launcher. Pass any additional
controller with `--controller`. Controllers in the flat directory are
checked automatically.

```sh
python3 -B Tools/PrAI/test_stage.py
python3 -B Tools/PrAI/stage.py "$work/build" "$runtime" "$work/patch" \
    --controller "$kindle/prai-wpe" --controller "$android/libprmain.so"
(cd "$work/patch" && shasum -a 256 -c SHA256SUMS)
```

Use the pair together in an isolated copy. Retain the existing package
checks, update the device manifest and record the exact source revision
and notices. A static check cannot confirm process startup, runtime
library loading, TLS, paint delivery or site acceptance. Exercise the
local JS and pointer fixture, an offline document, storage, worker and
canvas tests, and normal interactive browsing. Monitor process RSS,
system headroom and clean shutdown. Roll back both libraries and the
manifest together on failure. Resolve build path warnings and review the
corresponding source and license requirements before distribution.

## Renderer and memory policy

The launcher sets both `WPE_PLATFORM=headless` and
`WPE_HEADLESS_CPU_ONLY=1` before constructing WebKit objects. This
opts into the existing non-composited shared-memory renderer. It avoids
software GPU composition and leaves presentation acknowledgements on
WebKit's normal clock. Other WPE callers retain the upstream defaults.

On system-malloc builds the same opt-in enables WebProcess periodic
memory checks only when the embedder supplied a memory budget and
pressure monitoring is allowed. Linux measures resident memory, including
mapped libraries. Keep the independent system and per-process watchdogs.
JavaScriptCore now compares the machine's RAM in MiB with its heap
growth threshold so the 16 GiB default fits a 32-bit calculation.

The CMake build retains upstream sandbox support. The target launcher
must enforce isolation before opening network content. A legacy kernel
without seccomp has weaker protection than a current desktop kernel.
Keep those sessions restricted to the application's reviewed origins.
