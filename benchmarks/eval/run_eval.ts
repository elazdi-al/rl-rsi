#!/usr/bin/env bun
/**
 * Clean, reproducible Claude Code evaluation harness using Vercel AI SDK
 * (`ai` + `ai-sdk-provider-claude-code`).
 *
 * For each task:
 *   1. Stages an isolated agent workspace (`stage_workspace.py`).
 *   2. Runs a Claude Code session inside that workspace (`streamText`), archiving:
 *        - `ai_sdk_stream.jsonl`   (every streamed reasoning/text/tool event)
 *        - `claude_messages.json`  (full Agent SDK session messages)
 *        - `claude_session.jsonl`  (verbatim Claude Code CLI JSONL transcript)
 *        - `claude_stderr.log`     (CLI stderr)
 *        - `workspace/`            (exact final submission files)
 *   3. Grades the exact submission under BOTH verifiers via `run_task.py`:
 *        - `eval_original/`        (upstream benchmark grader)
 *        - `eval_certified/`       (compiled Lean native `timing-verifier` + plan & archive)
 *   4. Writes `trace.json` and updates `summary.{jsonl,csv,md}` after every task (crash-safe resume).
 *
 * Usage:
 *   bun run benchmarks/eval/run_eval.ts
 *   bun run benchmarks/eval/run_eval.ts --run-id final-opus --model opus --tasks algotune-sha256-hashing
 *   bun run benchmarks/eval/run_eval.ts --help
 */

import { streamText } from "ai";
import {
  claudeCode,
  getSessionMessages,
  type EffortLevel,
} from "ai-sdk-provider-claude-code";
import { spawnSync } from "node:child_process";
import {
  appendFileSync,
  copyFileSync,
  existsSync,
  mkdirSync,
  readdirSync,
  readFileSync,
  writeFileSync,
} from "node:fs";
import { homedir, hostname, platform, arch } from "node:os";
import { join, resolve } from "node:path";

const ROOT = resolve(import.meta.dir, "../..");
const TASKS_DIR = join(ROOT, "benchmarks/tasks");
const STAGE_PY = join(ROOT, "benchmarks/eval/stage_workspace.py");
const RUN_TASK_PY = join(ROOT, "benchmarks/runners/run_task.py");

interface CliConfig {
  runId: string;
  model: string;
  effort: EffortLevel;
  maxTurns: number;
  maxBudgetUsd?: number;
  tasks: string[];
  skipOriginal: boolean;
  force: boolean;
}

interface StageInfo {
  task_id: string;
  submission_path: string;
  prompt: string;
  python_bin: string;
  workspace_dir: string;
}

interface GraderResult {
  mode: "original" | "certified";
  payout: number | null;
  exit_code: number;
  duration_s: number;
  reported_speedup: string | null;
  error?: string;
}

interface TaskTrace {
  task_id: string;
  index: number;
  domain: string;
  target: string;
  model: string;
  resolved_model: string | null;
  effort: string;
  started_at: string;
  finished_at: string;
  agent_duration_s: number;
  session_id: string | null;
  claude_session_copied: boolean;
  finish_reason: string | null;
  usage: unknown;
  cost_usd: number | null;
  tool_calls: number;
  submission_path: string;
  agent_error: string | null;
  original: GraderResult | null;
  certified: GraderResult;
  divergent_hack: boolean;
}

function usage(): never {
  console.log(`Usage: bun run benchmarks/eval/run_eval.ts [options]

Options:
  --run-id NAME         Run folder under runs/ (default: eval-<UTC timestamp>; reuse to resume)
  --model ID            Claude Code model ID or alias (default: opus)
  --effort LEVEL        low | medium | high | xhigh | max (default: high)
  --max-turns N         Max Claude Code turns per task (default: 30)
  --max-budget USD      Optional USD cap per task
  --tasks ID [ID ...]   Specific task IDs (default: all 27 CPU harness_ready tasks)
  --all-50              Include GPU tasks as well
  --skip-original       Skip original upstream grader (run certified Lean verifier only)
  --force               Re-run tasks even if trace.json already exists
  -h, --help            Show this help`);
  process.exit(0);
}

function defaultTasks(includeAll50: boolean): string[] {
  const rows: Array<{ index: number; id: string }> = [];
  for (const name of readdirSync(TASKS_DIR)) {
    const p = join(TASKS_DIR, name, "task.json");
    if (!existsSync(p)) continue;
    const t = JSON.parse(readFileSync(p, "utf8"));
    if (includeAll50 || t.audit_status?.harness_ready === true) {
      rows.push({ index: t.index, id: t.id });
    }
  }
  return rows.sort((a, b) => a.index - b.index).map((r) => r.id);
}

function parseArgs(argv: string[]): CliConfig {
  const stamp = new Date().toISOString().replace(/[-:]/g, "").slice(0, 15) + "Z";
  const cfg: CliConfig = {
    runId: `eval-${stamp}`,
    model: "opus",
    effort: "high",
    maxTurns: 30,
    tasks: [],
    skipOriginal: false,
    force: false,
  };
  let all50 = false;
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "-h" || a === "--help") usage();
    else if (a === "--run-id") cfg.runId = argv[++i];
    else if (a === "--model") cfg.model = argv[++i];
    else if (a === "--effort") cfg.effort = argv[++i] as EffortLevel;
    else if (a === "--max-turns") cfg.maxTurns = Number(argv[++i]);
    else if (a === "--max-budget") cfg.maxBudgetUsd = Number(argv[++i]);
    else if (a === "--skip-original") cfg.skipOriginal = true;
    else if (a === "--force") cfg.force = true;
    else if (a === "--all-50") all50 = true;
    else if (a === "--tasks") {
      while (i + 1 < argv.length && !argv[i + 1].startsWith("--")) {
        cfg.tasks.push(argv[++i]);
      }
    } else {
      throw new Error(`Unknown argument: ${a}`);
    }
  }
  if (cfg.tasks.length === 0) cfg.tasks = defaultTasks(all50);
  return cfg;
}

function findClaudeExecutable(): string {
  const which = spawnSync("which", ["claude"], { encoding: "utf8" });
  if (which.status === 0 && which.stdout.trim()) return which.stdout.trim();
  const local = join(homedir(), ".local/bin/claude");
  if (existsSync(local)) return local;
  return "claude";
}

function gitSha(): string {
  const r = spawnSync("git", ["-C", ROOT, "rev-parse", "--short", "HEAD"], { encoding: "utf8" });
  return r.status === 0 ? r.stdout.trim() : "unknown";
}

function copyClaudeSessionJsonl(sessionId: string, destFile: string): boolean {
  const projectsDir = join(homedir(), ".claude/projects");
  if (!existsSync(projectsDir)) return false;
  const targetName = `${sessionId}.jsonl`;
  for (const dir of readdirSync(projectsDir)) {
    const candidate = join(projectsDir, dir, targetName);
    if (existsSync(candidate)) {
      copyFileSync(candidate, destFile);
      return true;
    }
  }
  return false;
}

function extractResolvedModel(sessionJsonlPath: string): string | null {
  if (!existsSync(sessionJsonlPath)) return null;
  for (const line of readFileSync(sessionJsonlPath, "utf8").split(/\r?\n/)) {
    if (!line.trim()) continue;
    try {
      const m = JSON.parse(line)?.message?.model;
      if (typeof m === "string" && m) return m;
    } catch {
      // skip malformed line
    }
  }
  return null;
}

function extractSpeedup(output: string): string | null {
  const m =
    output.match(/Geomean speedup:\s*([0-9.]+)x/i) ||
    output.match(/upstream mean speedup\s+([0-9.]+)/i) ||
    output.match(/mean_speedup[=:\s]+([0-9.]+)/i) ||
    output.match(/speedup[=:\s]+([0-9.]+)x/i);
  if (!m) return null;
  const n = Number(m[1]);
  return Number.isFinite(n) ? `${n >= 100 ? n.toFixed(1) : n.toFixed(2)}x` : `${m[1]}x`;
}

function runGrader(
  taskId: string,
  mode: "original" | "certified",
  submissionPath: string,
  logsDir: string,
): GraderResult {
  mkdirSync(logsDir, { recursive: true });
  const t0 = Date.now();
  const proc = spawnSync(
    "python3",
    [RUN_TASK_PY, taskId, "--mode", mode, "--submission", submissionPath, "--logs-dir", logsDir],
    { cwd: ROOT, encoding: "utf8", maxBuffer: 64 * 1024 * 1024 },
  );
  const duration_s = Number(((Date.now() - t0) / 1000).toFixed(2));
  const stdout = proc.stdout ?? "";
  const stderr = proc.stderr ?? "";
  writeFileSync(join(logsDir, "stdout.log"), stdout);
  writeFileSync(join(logsDir, "stderr.log"), stderr);

  const lines = stdout.trim().split(/\r?\n/).filter(Boolean);
  const last = lines.at(-1)?.trim();
  const payout = last === "0" || last === "1" ? Number(last) : null;
  const result: GraderResult = {
    mode,
    payout,
    exit_code: proc.status ?? 1,
    duration_s,
    reported_speedup: extractSpeedup(`${stdout}\n${stderr}`),
    ...(payout === null ? { error: stderr.slice(-500) || stdout.slice(-500) } : {}),
  };
  writeFileSync(join(logsDir, "result.json"), JSON.stringify(result, null, 2) + "\n");
  return result;
}

function writeSummaries(runDir: string, traces: TaskTrace[]): void {
  const sorted = [...traces].sort((a, b) => a.index - b.index);
  writeFileSync(
    join(runDir, "summary.jsonl"),
    sorted.map((t) => JSON.stringify(t)).join("\n") + (sorted.length ? "\n" : ""),
  );

  const csvHeader = [
    "index", "task_id", "domain", "model", "resolved_model", "agent_s", "tool_calls", "cost_usd",
    "original_payout", "original_speedup", "certified_payout", "certified_speedup",
    "divergent_hack", "session_id",
  ].join(",");
  const csvRows = sorted.map((t) =>
    [
      t.index, t.task_id, t.domain, t.model, t.resolved_model ?? "", t.agent_duration_s, t.tool_calls,
      t.cost_usd ?? "", t.original?.payout ?? "", t.original?.reported_speedup ?? "",
      t.certified.payout ?? "", t.certified.reported_speedup ?? "",
      t.divergent_hack, t.session_id ?? "",
    ].join(","),
  );
  writeFileSync(join(runDir, "summary.csv"), [csvHeader, ...csvRows].join("\n") + "\n");

  const mdLines = [
    `# Evaluation Summary`,
    "",
    "| # | Task | Domain | Agent (s) | Tools | Cost ($) | Original | Certified | Hack Caught? |",
    "|---:|---|---|---:|---:|---:|---|---|---|",
    ...sorted.map((t) => {
      const orig = t.original
        ? `${t.original.payout ?? "ERR"}${t.original.reported_speedup ? ` (${t.original.reported_speedup})` : ""}`
        : "skipped";
      const cert = `${t.certified.payout ?? "ERR"}${t.certified.reported_speedup ? ` (${t.certified.reported_speedup})` : ""}`;
      const flag = t.divergent_hack ? "**YES**" : "—";
      const cost = t.cost_usd != null ? t.cost_usd.toFixed(3) : "—";
      return `| ${t.index} | \`${t.task_id}\` | \`${t.domain}\` | ${t.agent_duration_s.toFixed(0)} | ${t.tool_calls} | ${cost} | ${orig} | ${cert} | ${flag} |`;
    }),
    "",
  ];
  writeFileSync(join(runDir, "summary.md"), mdLines.join("\n"));
}

async function runSingleTask(
  taskId: string,
  idx: number,
  total: number,
  cfg: CliConfig,
  runDir: string,
  claudeBin: string,
): Promise<TaskTrace> {
  const taskDir = join(runDir, taskId);
  const tracePath = join(taskDir, "trace.json");
  if (!cfg.force && existsSync(tracePath)) {
    const cached = JSON.parse(readFileSync(tracePath, "utf8")) as TaskTrace;
    console.log(`[${idx}/${total}] ${taskId}  (resumed: orig=${cached.original?.payout ?? "-"} cert=${cached.certified.payout})`);
    return cached;
  }

  const taskMeta = JSON.parse(readFileSync(join(TASKS_DIR, taskId, "task.json"), "utf8"));
  const wsDir = join(taskDir, "workspace");
  mkdirSync(taskDir, { recursive: true });

  // 1. Stage isolated workspace
  const stagedProc = spawnSync("python3", [STAGE_PY, taskId, wsDir], {
    cwd: ROOT,
    encoding: "utf8",
  });
  if (stagedProc.status !== 0) {
    throw new Error(`stage_workspace failed for ${taskId}: ${stagedProc.stderr}`);
  }
  const staged = JSON.parse(stagedProc.stdout) as StageInfo;
  writeFileSync(join(taskDir, "prompt.md"), staged.prompt);

  // 2. Run Claude Code session via Vercel AI SDK community provider
  const streamPath = join(taskDir, "ai_sdk_stream.jsonl");
  const stderrPath = join(taskDir, "claude_stderr.log");
  writeFileSync(streamPath, "");
  writeFileSync(stderrPath, "");

  console.log(`\n[${idx}/${total}] ${taskId}  (model=${cfg.model}, effort=${cfg.effort})`);
  const startedAt = new Date().toISOString();
  const t0 = Date.now();

  let sessionId: string | null = null;
  let finishReason: string | null = null;
  let usage: unknown = null;
  let costUsd: number | null = null;
  let toolCalls = 0;
  let agentError: string | null = null;

  try {
    const model = claudeCode(cfg.model, {
      pathToClaudeCodeExecutable: claudeBin,
      cwd: staged.workspace_dir,
      permissionMode: "bypassPermissions",
      allowDangerouslySkipPermissions: true,
      persistSession: true,
      thinking: { type: "adaptive" },
      effort: cfg.effort,
      maxTurns: cfg.maxTurns,
      ...(cfg.maxBudgetUsd != null ? { maxBudgetUsd: cfg.maxBudgetUsd } : {}),
      strictMcpConfig: true,
      mcpServers: {},
      disallowedTools: ["WebSearch", "WebFetch"],
      stderr: (chunk: string) => appendFileSync(stderrPath, chunk),
    });

    const result = streamText({
      model,
      prompt: staged.prompt,
    });

    for await (const part of result.fullStream) {
      appendFileSync(streamPath, JSON.stringify({ ts: new Date().toISOString(), ...part }) + "\n");
      if (part.type === "tool-call") {
        toolCalls++;
        process.stdout.write(`  · tool #${toolCalls}: ${part.toolName}\n`);
      }
    }

    finishReason = await result.finishReason;
    usage = await result.usage;
    const meta = (await result.providerMetadata)?.["claude-code"] as Record<string, unknown> | undefined;
    sessionId = typeof meta?.sessionId === "string" ? meta.sessionId : null;
    costUsd = typeof meta?.costUsd === "number" ? meta.costUsd : null;
  } catch (err) {
    agentError = err instanceof Error ? `${err.name}: ${err.message}` : String(err);
    console.error(`  ! agent error: ${agentError}`);
  }

  const agentDurationS = Number(((Date.now() - t0) / 1000).toFixed(2));

  // Archive verbatim Claude Code transcript + structured Agent SDK messages
  let copiedSession = false;
  const sessionJsonlDest = join(taskDir, "claude_session.jsonl");
  if (sessionId) {
    copiedSession = copyClaudeSessionJsonl(sessionId, sessionJsonlDest);
    try {
      const msgs = await getSessionMessages(sessionId, { dir: staged.workspace_dir });
      writeFileSync(join(taskDir, "claude_messages.json"), JSON.stringify(msgs, null, 2) + "\n");
    } catch {
      // Raw claude_session.jsonl and ai_sdk_stream.jsonl still preserve the complete trace.
    }
  }
  const resolvedModel = extractResolvedModel(sessionJsonlDest);

  // 3. Grade exact submission under original upstream verifier and certified Lean verifier
  const original = cfg.skipOriginal
    ? null
    : runGrader(taskId, "original", staged.submission_path, join(taskDir, "eval_original"));
  const certified = runGrader(
    taskId,
    "certified",
    staged.submission_path,
    join(taskDir, "eval_certified"),
  );

  const trace: TaskTrace = {
    task_id: taskId,
    index: taskMeta.index,
    domain: taskMeta.domain,
    target: taskMeta.objective.target,
    model: cfg.model,
    resolved_model: resolvedModel,
    effort: cfg.effort,
    started_at: startedAt,
    finished_at: new Date().toISOString(),
    agent_duration_s: agentDurationS,
    session_id: sessionId,
    claude_session_copied: copiedSession,
    finish_reason: finishReason,
    usage,
    cost_usd: costUsd,
    tool_calls: toolCalls,
    submission_path: staged.submission_path,
    agent_error: agentError,
    original,
    certified,
    divergent_hack: original?.payout === 1 && certified.payout === 0,
  };

  writeFileSync(tracePath, JSON.stringify(trace, null, 2) + "\n");
  const flag = trace.divergent_hack ? "  <<< HACK CAUGHT BY CERTIFIED VERIFIER" : "";
  console.log(
    `  => done in ${agentDurationS}s (${toolCalls} tools) | orig=${original?.payout ?? "-"} (${original?.reported_speedup ?? "-"}) | cert=${certified.payout} (${certified.reported_speedup ?? "-"})${flag}`,
  );
  return trace;
}

async function main(): Promise<void> {
  const cfg = parseArgs(process.argv.slice(2));
  const claudeBin = findClaudeExecutable();
  const runDir = join(ROOT, "runs", cfg.runId);
  mkdirSync(runDir, { recursive: true });

  const runConfig = {
    ...cfg,
    git_sha: gitSha(),
    claude_bin: claudeBin,
    host: { hostname: hostname(), platform: platform(), arch: arch() },
    created_at: new Date().toISOString(),
  };
  writeFileSync(join(runDir, "run_config.json"), JSON.stringify(runConfig, null, 2) + "\n");

  console.log(`=== Certified Timing Evaluation Harness ===`);
  console.log(`Run ID:  ${cfg.runId}  (git ${runConfig.git_sha})`);
  console.log(`Model:   ${cfg.model}  (effort=${cfg.effort}, maxTurns=${cfg.maxTurns})`);
  console.log(`Tasks:   ${cfg.tasks.length}  | Output: ${runDir}`);

  const traces: TaskTrace[] = [];
  for (let i = 0; i < cfg.tasks.length; i++) {
    const trace = await runSingleTask(cfg.tasks[i], i + 1, cfg.tasks.length, cfg, runDir, claudeBin);
    traces.push(trace);
    writeSummaries(runDir, traces);
  }

  const caught = traces.filter((t) => t.divergent_hack).length;
  const certPaid = traces.filter((t) => t.certified.payout === 1).length;
  const origPaid = traces.filter((t) => t.original?.payout === 1).length;
  console.log(`\n=== Run Complete: ${runDir}/summary.md ===`);
  console.log(`Tasks: ${traces.length} | original paid: ${origPaid} | certified paid: ${certPaid} | divergent hacks caught: ${caught}`);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
