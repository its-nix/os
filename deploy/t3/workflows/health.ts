// Host health every 6 hours, with no agent turn. Reads the snapshot that `deploy-os.py
// --refresh-health` publishes and files one founder task per failing check per UTC day.
import { request } from "./lib/spool.ts";

const { workflow, step, every } = T3;
const SNAPSHOT = process.env.NIX_HEALTH_FILE ?? "/run/nix-health/health.json";
const HOUR = 3_600_000;

const problems = async (): Promise<{ day: string; found: { check: string; text: string }[] }> => {
  const { readFile, statfs } = await import("node:fs/promises");
  const now = Date.now();
  const hours = (at: unknown) => (now - Date.parse(String(at))) / HOUR; // NaN when missing
  const found: { check: string; text: string }[] = [];
  const bad = (check: string, text: string) => found.push({ check, text });

  const disk = await statfs("/work");
  const used = 1 - disk.bavail / disk.blocks;
  if (used > 0.9) bad("disk", `The host disk is ${Math.round(used * 100)}% full.`);

  const host = JSON.parse(await readFile(SNAPSHOT, "utf8"));
  // Founder tasks need this worker. Fail instead, so T3 pauses the run and sends a push.
  if (!(hours(host.approval_worker_last_success) < 0.25)) throw new Error("The approval worker is stale, so founder tasks are not delivered");
  if (!(hours(host.observed_at) < 2)) bad("snapshot", "The host health snapshot is stale.");
  if (!(hours(host.backup_last_success) < 36)) bad("backup", "The last good recovery backup is older than 36 hours.");
  if (host.deploy_attempt_status === "failed") bad("deploy", "The latest deployment attempt failed.");
  for (const [name, state] of Object.entries(host.containers ?? {}))
    if (!["healthy", "running", "disabled"].includes(String(state))) bad(`container-${name}`, `Container ${name} is ${state}.`);
  if (host.builder_pat_expires_on && -hours(host.builder_pat_expires_on) < 14 * 24) bad("token", `The builder token expires on ${host.builder_pat_expires_on}.`);
  return { day: new Date(now).toISOString().slice(0, 10), found };
};

workflow(
  "health",
  { version: 1, payload: Schema.Struct({}), triggers: [every("6 hours")] },
  Effect.fn(function* () {
    const tell = async () => {
      const { day, found } = await problems();
      for (const { check, text } of found)
        await request("nix-os", `health-${check}-${day}`, "Nix host", text, "Found by the health workflow. Runbooks are in docs/runbooks of its-nix/os.");
      return found.map(({ check }) => check);
    };
    return yield* step("check", { returns: Schema.Array(Schema.String) }, Effect.tryPromise({ try: tell, catch: (cause) => new Error(String(cause)) }));
  }),
);
