package main

import (
	"fmt"
	"os/exec"
	"path/filepath"
)

const pythonVersionCheck = "import sys; assert sys.version_info[:2] == (3, 12), 'expected Python 3.12, found ' + sys.version"

const pythonAppCheck = "import fastapi, uvicorn, httpx, multipart, PIL, webview, anthropic; import puppytrinity.server as server; server._routes(); print('PUPPYTRINITY runtime dependencies OK')"

func pythonHealthy(p paths, env []string) bool {
	cmd := exec.Command(p.py, "-c", pythonVersionCheck)
	cmd.Env, cmd.Dir = env, p.app
	hideChildWindow(cmd)
	return cmd.Run() == nil
}

func appHealthError(p paths, env []string) error {
	cmd := exec.Command(p.py, "-c", pythonAppCheck)
	cmd.Env, cmd.Dir = env, p.app
	hideChildWindow(cmd)
	out, err := cmd.CombinedOutput()
	if err != nil {
		return fmt.Errorf("%s: %w", string(out), err)
	}
	return nil
}

func appHealthy(p paths, env []string) bool {
	return appHealthError(p, env) == nil
}

func dependencyStatePath(p paths) string {
	return filepath.Join(p.markers, "requirements")
}
