#!/usr/bin/env node
// Start the API and the dashboard together for local development.
// Usage (from the repository root): pnpm dev
// Press Ctrl+C once to stop both. If one service exits, the other is stopped too.
import { spawn, spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";
import readline from "node:readline";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const isWindows = process.platform === "win32";
const useColor = process.stdout.isTTY && !process.env.NO_COLOR;

const services = [
  {
    name: "api",
    color: 36,
    cwd: path.join(root, "apps", "api"),
    command: "uv run uvicorn src.main:app --reload",
  },
  {
    name: "dashboard",
    color: 35,
    cwd: root,
    command: "pnpm --filter @embaid/dashboard dev",
  },
];

if (!existsSync(path.join(root, "apps", "api", ".env"))) {
  console.warn(
    "apps/api/.env not found. Create it first with:\n" +
      "  cd apps/api && uv run python -m src.setup\n" +
      "or copy apps/api/.env.example to apps/api/.env (see README, Getting started).",
  );
  process.exit(1);
}

const width = Math.max(...services.map((s) => s.name.length));
const label = (s) => {
  const text = `[${s.name.padEnd(width)}]`;
  return useColor ? `\x1b[${s.color}m${text}\x1b[0m` : text;
};

const running = new Set();
let shuttingDown = false;
let exitCode = 0;

function pipe(stream, out, prefix) {
  readline.createInterface({ input: stream }).on("line", (line) => {
    out.write(`${prefix} ${line}\n`);
  });
}

function stop(child) {
  if (child.exitCode !== null || child.signalCode !== null) return;
  if (isWindows) {
    // The shell wrapper does not forward signals; kill the whole process tree.
    spawnSync("taskkill", ["/pid", String(child.pid), "/T", "/F"], { stdio: "ignore" });
  } else {
    try {
      process.kill(-child.pid, "SIGTERM");
    } catch {
      // Already gone.
    }
  }
}

function shutdown(code) {
  if (shuttingDown) return;
  shuttingDown = true;
  exitCode = code;
  for (const child of running) stop(child);
}

for (const service of services) {
  const child = spawn(service.command, {
    cwd: service.cwd,
    shell: true,
    detached: !isWindows,
    env: { ...process.env, FORCE_COLOR: useColor ? "1" : "0" },
    stdio: ["ignore", "pipe", "pipe"],
  });
  running.add(child);
  const prefix = label(service);
  pipe(child.stdout, process.stdout, prefix);
  pipe(child.stderr, process.stderr, prefix);

  child.on("error", (error) => {
    console.error(`${prefix} failed to start: ${error.message}`);
    shutdown(1);
  });
  child.on("exit", (code, signal) => {
    running.delete(child);
    if (!shuttingDown) {
      console.error(`${prefix} exited (${signal ?? `code ${code}`}); stopping the other services.`);
      shutdown(code || 1);
    }
    if (running.size === 0) process.exit(exitCode);
  });
}

for (const signal of ["SIGINT", "SIGTERM"]) {
  process.on(signal, () => shutdown(0));
}
