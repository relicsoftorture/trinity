// PUPPYTRINITY launcher: first run installs a private Python and the app's
// libraries into a folder next to the exe, then starts the app. Later runs
// start straight away. No admin rights needed.
package main

import (
	"archive/tar"
	"archive/zip"
	"compress/gzip"
	"crypto/sha256"
	"embed"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"io/fs"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"time"
)

//go:embed all:payload
var payload embed.FS

const (
	appName       = "PUPPYTRINITY"
	legacyName    = "ArtFinder" // the app's name before it was renamed: its folder is taken over
	pythonVersion = "3.12"
	uvVersion     = "0.13.10"
)

type paths struct {
	exeDir, home, files, app, runtime, venv, uv, py, markers string
}

var launcherLog *os.File

func main() {
	redirectLauncherLog()
	repair := flag.Bool("repair", false, "reinstall the Python packages")
	browser := flag.Bool("browser", false, "open in your web browser instead of an app window")
	setupOnly := flag.Bool("setup-only", false, "install everything, then exit without starting")
	profile := flag.String("profile", "", "keep settings, favourites and the encrypted key vault in this folder (e.g. D:\\TrinityProfile)")
	flag.Parse()

	if err := run(*repair, *browser, *setupOnly, *profile); err != nil {
		fmt.Fprintln(os.Stderr, "ERROR:", err)
		fmt.Fprintln(os.Stderr, "See launcher.log beside the app for details.")
		os.Exit(1)
	}
}

func run(repair, browser, setupOnly bool, profile string) error {
	p, err := layout()
	if err != nil {
		return err
	}
	fmt.Printf("%s  -  files in %s\n\n", appName, p.home)
	if profile != "" {
		if err := setProfileLocation(p, profile); err != nil {
			return err
		}
	}

	step("Unpacking app")
	appHash, err := extractPayload(p.app)
	if err != nil {
		return fmt.Errorf("unpacking app: %w", err)
	}

	if err := ensureUV(p); err != nil {
		return err
	}
	env := baseEnv(p)

	// A path existing is not proof that Python or its environment is usable.
	// Validate the interpreter and every mandatory runtime import on every launch.
	if repair || !pythonHealthy(p, env) {
		step("Setting up private Python " + pythonVersion)
		_ = os.RemoveAll(p.venv)
		_ = os.Remove(filepath.Join(p.markers, "requirements"))
		if err := sh(env, "", p.uv, "python", "install", pythonVersion); err != nil {
			return fmt.Errorf("installing Python %s: %w", pythonVersion, err)
		}
		if err := sh(env, "", p.uv, "venv", "--allow-existing", "--python", pythonVersion, p.venv); err != nil {
			return fmt.Errorf("creating private Python environment: %w", err)
		}
	}

	reqHash := hashFile(filepath.Join(p.app, "requirements.txt"))
	if repair || readMarker(p, "requirements") != reqHash || !appHealthy(p, env) {
		step("Checking and installing required Python libraries")
		if err := sh(env, p.app, p.uv, "pip", "install", "--python", p.py, "-r", "requirements.txt"); err != nil {
			return fmt.Errorf("installing required libraries: %w", err)
		}
		if err := appHealthError(p, env); err != nil {
			fmt.Println("   Dependency verification failed; repairing the complete package set:", err)
			if installErr := sh(env, p.app, p.uv, "pip", "install", "--python", p.py, "--reinstall", "-r", "requirements.txt"); installErr != nil {
				return fmt.Errorf("repairing required libraries: %w", installErr)
			}
			if verifyErr := appHealthError(p, env); verifyErr != nil {
				return fmt.Errorf("required libraries still fail verification after repair: %w", verifyErr)
			}
		}
		setMarker(p, "requirements", reqHash)
	} else {
		step("Verifying installed Python dependencies")
	}

	setMarker(p, "app", appHash)

	if setupOnly {
		fmt.Println("\nSetup complete.")
		return nil
	}
	step("Starting " + appName)
	args := []string{"-m", "puppytrinity.app"}
	if browser {
		args = append(args, "--browser")
	}
	fmt.Println("   Saved images go to", filepath.Join(p.home, "saved"))
	fmt.Println("   Keep this window open while you use the app; closing it quits.")
	return sh(env, p.app, p.py, args...)
}

// setProfileLocation remembers a profile folder outside the Windows drive. The app reads this
// pointer at start (puppytrinity/config.py: profile_location.json) and, if the folder is missing
// later, warns instead of silently creating an empty profile.
func setProfileLocation(p paths, dir string) error {
	abs, err := filepath.Abs(dir)
	if err != nil || !filepath.IsAbs(abs) {
		return fmt.Errorf("-profile needs a full folder path such as D:\\TrinityProfile")
	}
	if err := os.MkdirAll(abs, 0o755); err != nil {
		return fmt.Errorf("can't use %s as the profile folder (is the drive connected?): %w", abs, err)
	}
	data, _ := json.Marshal(map[string]any{"profile_dir": abs, "set": float64(time.Now().Unix())})
	tmp := filepath.Join(p.home, "profile_location.json.tmp")
	if err := os.WriteFile(tmp, data, 0o600); err != nil {
		return err
	}
	if err := os.Rename(tmp, filepath.Join(p.home, "profile_location.json")); err != nil {
		return err
	}
	fmt.Println("   Profile folder:", abs)
	return nil
}

func layout() (paths, error) {
	exe, err := os.Executable()
	if err != nil {
		return paths{}, err
	}
	exe, _ = filepath.EvalSymlinks(exe)
	dir := filepath.Dir(exe)
	home := filepath.Join(dir, appName)
	migrated := false
	if old := filepath.Join(dir, legacyName); !exists(home) && exists(old) {
		// keep favourites, settings, follows and saved images: move the old folder to the new name
		if err := os.Rename(old, home); err == nil {
			migrated = true
			fmt.Printf("Moved your %s folder to %s (favourites and settings kept).\n", legacyName, appName)
		} else {
			fmt.Printf("Couldn't rename the %s folder (%v); using it as it is.\n", legacyName, err)
			home = old
		}
	}
	files := filepath.Join(home, "_internal")
	p := paths{exeDir: dir, home: home, files: files,
		app: filepath.Join(files, "app"), runtime: filepath.Join(files, "runtime"),
		venv: filepath.Join(files, "venv"), markers: filepath.Join(files, "state")}
	if runtime.GOOS == "windows" {
		p.uv = filepath.Join(p.runtime, "uv.exe")
		p.py = filepath.Join(p.venv, "Scripts", "python.exe")
	} else {
		p.uv = filepath.Join(p.runtime, "uv")
		p.py = filepath.Join(p.venv, "bin", "python")
	}
	for _, d := range []string{home, files, p.runtime, p.markers} {
		if err := os.MkdirAll(d, 0o755); err != nil {
			return p, fmt.Errorf("can't create %s (pick a folder you can write to): %w", d, err)
		}
	}
	if migrated {
		// a Python environment remembers where it was created: rebuild it in the new place
		// (quick: the downloaded packages are reused from the local cache)
		_ = os.RemoveAll(p.venv)
		_ = os.Remove(filepath.Join(p.markers, "requirements"))
	}
	return p, nil
}

func baseEnv(p paths) []string {
	env := os.Environ()
	add := map[string]string{
		"PUPPYTRINITY_HOME":     p.home,
		"PUPPYTRINITY_UV":       p.uv, // lets the app install the optional AI detector
		"HF_HOME":               filepath.Join(p.files, "models"),
		"UV_PYTHON_INSTALL_DIR": filepath.Join(p.runtime, "python"),
		"UV_CACHE_DIR":          filepath.Join(p.files, "cache"),
		"PYTHONUTF8":            "1",
	}
	for k, v := range add {
		env = append(env, k+"="+v)
	}
	return env
}

// ---------------------------------------------------------------- uv

func ensureUV(p paths) error {
	if exists(p.uv) {
		check := exec.Command(p.uv, "--version")
		hideChildWindow(check)
		if check.Run() == nil {
			return nil
		}
		fmt.Println("   Existing uv installation is damaged; downloading a clean copy.")
		_ = os.Remove(p.uv)
	}
	step("Downloading installer tool (uv)")
	var asset string
	switch runtime.GOOS + "/" + runtime.GOARCH {
	case "windows/amd64":
		asset = "uv-x86_64-pc-windows-msvc.zip"
	case "linux/amd64":
		asset = "uv-x86_64-unknown-linux-gnu.tar.gz"
	default:
		return fmt.Errorf("unsupported system %s/%s", runtime.GOOS, runtime.GOARCH)
	}
	urls := []string{
		"https://github.com/astral-sh/uv/releases/download/" + uvVersion + "/" + asset,
		"https://github.com/astral-sh/uv/releases/latest/download/" + asset,
	}
	var data []byte
	var err error
	for _, u := range urls {
		if data, err = download(u); err == nil {
			break
		}
	}
	if err != nil {
		return fmt.Errorf("downloading uv (check your internet connection): %w", err)
	}
	name := filepath.Base(p.uv)
	if strings.HasSuffix(asset, ".zip") {
		err = extractFromZip(data, name, p.uv)
	} else {
		err = extractFromTarGz(data, name, p.uv)
	}
	if err != nil {
		return fmt.Errorf("unpacking uv: %w", err)
	}
	return os.Chmod(p.uv, 0o755)
}

func download(url string) ([]byte, error) {
	c := &http.Client{Timeout: 10 * time.Minute}
	resp, err := c.Get(url)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return nil, fmt.Errorf("%s: HTTP %d", url, resp.StatusCode)
	}
	return io.ReadAll(resp.Body)
}

func extractFromZip(data []byte, name, dest string) error {
	r, err := zip.NewReader(bytesReaderAt(data), int64(len(data)))
	if err != nil {
		return err
	}
	for _, f := range r.File {
		if filepath.Base(f.Name) == name {
			rc, err := f.Open()
			if err != nil {
				return err
			}
			defer rc.Close()
			return writeFile(dest, rc)
		}
	}
	return errors.New(name + " not found in archive")
}

func extractFromTarGz(data []byte, name, dest string) error {
	gz, err := gzip.NewReader(strings.NewReader(string(data)))
	if err != nil {
		return err
	}
	tr := tar.NewReader(gz)
	for {
		h, err := tr.Next()
		if err != nil {
			return errors.New(name + " not found in archive")
		}
		if filepath.Base(h.Name) == name && h.Typeflag == tar.TypeReg {
			return writeFile(dest, tr)
		}
	}
}

// ---------------------------------------------------------------- payload

// extractPayload writes the embedded app into dir (only when it changed) and
// returns its hash. User data (settings, saved images) lives elsewhere.
func extractPayload(dir string) (string, error) {
	h := sha256.New()
	_ = fs.WalkDir(payload, "payload", func(path string, d fs.DirEntry, err error) error {
		if err == nil && !d.IsDir() {
			b, _ := payload.ReadFile(path)
			h.Write([]byte(path))
			h.Write(b)
		}
		return nil
	})
	sum := hex.EncodeToString(h.Sum(nil))[:16]
	stamp := filepath.Join(dir, ".payload")
	if b, err := os.ReadFile(stamp); err == nil && string(b) == sum {
		return sum, nil
	}
	_ = os.RemoveAll(filepath.Join(dir, "puppytrinity"))
	_ = os.RemoveAll(filepath.Join(dir, "artfinder")) // the package's name before the rename
	err := fs.WalkDir(payload, "payload", func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		rel, _ := filepath.Rel("payload", path)
		out := filepath.Join(dir, rel)
		if d.IsDir() {
			return os.MkdirAll(out, 0o755)
		}
		f, err := payload.Open(path)
		if err != nil {
			return err
		}
		defer f.Close()
		return writeFile(out, f)
	})
	if err != nil {
		return "", err
	}
	return sum, os.WriteFile(stamp, []byte(sum), 0o644)
}

// ---------------------------------------------------------------- helpers

func sh(env []string, dir, name string, args ...string) error {
	cmd := exec.Command(name, args...)
	cmd.Env = env
	cmd.Dir = dir
	if launcherLog != nil {
		cmd.Stdout, cmd.Stderr = launcherLog, launcherLog
	}
	hideChildWindow(cmd)
	return cmd.Run()
}

func lastLine(s string) string {
	lines := strings.Split(strings.TrimSpace(s), "\n")
	return lines[len(lines)-1]
}

func step(s string) { fmt.Println("==> " + s) }

func exists(p string) bool { _, err := os.Stat(p); return err == nil }

func writeFile(dest string, r io.Reader) error {
	if err := os.MkdirAll(filepath.Dir(dest), 0o755); err != nil {
		return err
	}
	f, err := os.Create(dest)
	if err != nil {
		return err
	}
	defer f.Close()
	_, err = io.Copy(f, r)
	return err
}

func hashFile(p string) string {
	b, _ := os.ReadFile(p)
	s := sha256.Sum256(b)
	return hex.EncodeToString(s[:])[:16]
}

func marker(p paths, name string) bool { return exists(filepath.Join(p.markers, name)) }
func readMarker(p paths, name string) string {
	b, _ := os.ReadFile(filepath.Join(p.markers, name))
	return string(b)
}
func setMarker(p paths, name, val string) {
	_ = os.WriteFile(filepath.Join(p.markers, name), []byte(val), 0o644)
}

func redirectLauncherLog() {
	exe, err := os.Executable()
	if err != nil { return }
	home := filepath.Join(filepath.Dir(exe), appName)
	if os.MkdirAll(home, 0o755) != nil { return }
	f, err := os.OpenFile(filepath.Join(home, "launcher.log"), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644)
	if err != nil { return }
	launcherLog = f
	os.Stdout, os.Stderr = f, f
}

type readerAt []byte

func (r readerAt) ReadAt(p []byte, off int64) (int, error) {
	if off >= int64(len(r)) {
		return 0, io.EOF
	}
	n := copy(p, r[off:])
	if n < len(p) {
		return n, io.EOF
	}
	return n, nil
}
func bytesReaderAt(b []byte) io.ReaderAt { return readerAt(b) }
