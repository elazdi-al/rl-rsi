#!/usr/bin/env bun
/**
 * MCP stdio server that is a session's only tool. `bash` runs one command in the session's sandbox.
 *
 * run_eval.ts configures it through the environment: SANDBOX_CONTAINER, SANDBOX_LOG, SANDBOX_MAX_TURNS and
 * SANDBOX_DEADLINE_MS. SANDBOX_CONTAINER is a Modal sandbox id ("sb-...") or a local Docker container name.
 * A turn is one executed command. Every call, executed or refused, is appended to
 * SANDBOX_LOG, so the log is the same for every model family. A restarted server resumes the count from it,
 * less a command that was in flight when the server died.
 */
import { spawn } from "node:child_process";
import { appendFileSync, existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { createInterface } from "node:readline";

const container = process.env.SANDBOX_CONTAINER!;
const logPath = process.env.SANDBOX_LOG!;
const maxTurns = Number(process.env.SANDBOX_MAX_TURNS);
const deadlineMs = Number(process.env.SANDBOX_DEADLINE_MS);
if (!container || !logPath || !(maxTurns > 0) || !(deadlineMs > 0)) {
  console.error("sandbox_tool: SANDBOX_CONTAINER, SANDBOX_LOG, SANDBOX_MAX_TURNS and SANDBOX_DEADLINE_MS are required");
  process.exit(2);
}

const DEFAULT_TIMEOUT_S = 120;
const MAX_TIMEOUT_S = 1200;
const MAX_OUTPUT_CHARS = 30_000;
const MAX_CAPTURE_BYTES = 4 << 20;

const TOOL = {
  name: "bash",
  description:
    "Run a bash command in the task container and return its combined stdout and stderr. " +
    "Each call is a fresh shell that starts in /app.",
  inputSchema: {
    type: "object",
    properties: {
      command: { type: "string", description: "The bash command line." },
      timeout_s: {
        type: "number",
        description: `Seconds before the command is killed. Default ${DEFAULT_TIMEOUT_S}, maximum ${MAX_TIMEOUT_S}.`,
      },
    },
    required: ["command"],
  },
};

let turns = existsSync(logPath)
  ? readFileSync(logPath, "utf8").split("\n").filter((l) => l && JSON.parse(l).turn !== undefined).length
  : 0;

type Result = { exit: number; output: string };

function dockerExec(command: string, timeoutS: number): Promise<Result> {
  return new Promise((done) => {
    // `timeout` runs inside the container so that the kill reaches the command, not only the docker client.
    const child = spawn(
      "docker",
      ["exec", container, "timeout", "-k", "5", String(timeoutS), "bash", "-c", command],
      { stdio: ["ignore", "pipe", "pipe"] },
    );
    const chunks: Buffer[] = [];
    let captured = 0;
    const keep = (c: Buffer) => {
      if (captured < MAX_CAPTURE_BYTES) chunks.push(c);
      captured += c.length;
    };
    child.stdout.on("data", keep);
    child.stderr.on("data", keep);
    child.on("close", (code) => done({ exit: code ?? -1, output: Buffer.concat(chunks).toString("utf8") }));
  });
}

// One modal_box.py process stays attached to the sandbox, so a command costs one round trip, not a client start.
let bridge: ReturnType<typeof spawn> | null = null;
const waiting = new Map<number, (r: Result) => void>();
let calls = 0;

function attach(): void {
  const child = (bridge = spawn("uv", ["run", "--quiet", "--script", join(import.meta.dir, "modal_box.py"), "serve", container], {
    stdio: ["pipe", "pipe", "inherit"],
  }));
  createInterface({ input: child.stdout! }).on("line", (line) => {
    const r = JSON.parse(line);
    waiting.get(r.id)?.(r);
    waiting.delete(r.id);
  });
  child.on("close", () => {
    if (bridge === child) bridge = null;
    for (const done of waiting.values()) done({ exit: -1, output: "not started: the connection to the sandbox closed" });
    waiting.clear();
  });
}

function modalExec(command: string, timeoutS: number): Promise<Result> {
  if (!bridge) attach();
  return new Promise((done) => {
    const id = ++calls;
    waiting.set(id, done);
    bridge!.stdin!.write(JSON.stringify({ id, command, timeout_s: timeoutS }) + "\n");
  });
}

const onModal = container.startsWith("sb-");
const exec = onModal ? modalExec : dockerExec;
if (onModal) attach();

function clip(text: string): string {
  if (text.length <= MAX_OUTPUT_CHARS) return text;
  const head = text.slice(0, (MAX_OUTPUT_CHARS * 2) / 3);
  const tail = text.slice(-MAX_OUTPUT_CHARS / 3);
  return `${head}\n[... ${text.length - MAX_OUTPUT_CHARS} characters omitted ...]\n${tail}`;
}

async function bash(args: { command?: unknown; timeout_s?: unknown }): Promise<string> {
  const command = String(args?.command ?? "");
  const ts = new Date().toISOString();
  const leftS = (deadlineMs - Date.now()) / 1000;
  const refused = leftS <= 0 ? "time budget" : turns >= maxTurns ? "command budget" : null;
  if (refused) {
    appendFileSync(logPath, JSON.stringify({ ts, command, refused }) + "\n");
    return `Not run: the ${refused} for this session is used up. No further command will run. Give your final answer.`;
  }
  const turn = ++turns;
  const asked = Number(args?.timeout_s) > 0 ? Number(args.timeout_s) : DEFAULT_TIMEOUT_S;
  const timeoutS = Math.max(1, Math.ceil(Math.min(asked, MAX_TIMEOUT_S, leftS)));
  const t0 = Date.now();
  // A command that cannot be started, such as one with a NUL byte, still uses up its turn.
  const { exit, output } = await exec(command, timeoutS).catch((e) => ({ exit: -1, output: `not started: ${e.message}` }));
  const seconds = Number(((Date.now() - t0) / 1000).toFixed(2));
  const shown = clip(output);
  appendFileSync(logPath, JSON.stringify({ ts, turn, command, timeout_s: timeoutS, exit, seconds, output: shown }) + "\n");
  const status = exit === 124 || (exit === 137 && seconds >= timeoutS) ? `killed after ${timeoutS} s` : `exit ${exit}`;
  const minutesLeft = Math.max(0, Math.floor((deadlineMs - Date.now()) / 60_000));
  return `${shown}\n[${status} | command ${turn} of ${maxTurns} | ${minutesLeft} min left]`;
}

const send = (message: object) => process.stdout.write(JSON.stringify(message) + "\n");

for await (const line of createInterface({ input: process.stdin })) {
  let msg: { id?: unknown; method?: string; params?: any };
  try {
    msg = JSON.parse(line);
  } catch {
    continue;
  }
  if (msg.id === undefined) continue;
  const reply = (result: unknown) => send({ jsonrpc: "2.0", id: msg.id, result });
  if (msg.method === "initialize") {
    reply({
      protocolVersion: msg.params?.protocolVersion ?? "2024-11-05",
      capabilities: { tools: {} },
      serverInfo: { name: "shell", version: "1" },
    });
  } else if (msg.method === "tools/list") {
    reply({ tools: [TOOL] });
  } else if (msg.method === "tools/call" && msg.params?.name === TOOL.name) {
    void bash(msg.params.arguments ?? {}).then((text) => reply({ content: [{ type: "text", text }] }));
  } else if (msg.method === "ping") {
    reply({});
  } else {
    send({ jsonrpc: "2.0", id: msg.id, error: { code: -32601, message: `unsupported: ${msg.method}` } });
  }
}
bridge?.stdin?.end();
