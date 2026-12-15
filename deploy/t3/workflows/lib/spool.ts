// Requests for the host approval worker (scripts/approval/worker.py), which turns each one into one
// private Todoist task. The worker dedupes on action_id, so writing a request twice is safe.
// T3 loads this file once: restart the server after changing it.
import { createHash } from "node:crypto";
import { readFile, rename, writeFile } from "node:fs/promises";

const OUTBOX = process.env.NIX_APPROVAL_OUTBOX ?? "/run/nix-approvals-outbox";
const STATUS = process.env.NIX_APPROVAL_STATUS ?? "/run/nix-approvals-status";

// The worker refuses backticks, control characters and empty fields.
export const clean = (text: string, limit: number): string =>
  Array.from(text.replace(/[`\p{C}]+/gu, " ").replace(/\s+/g, " ").trim()).slice(0, limit).join("").trim() || "-";

export const request = async (venture: string, id: string, target: string, task: string, why: string): Promise<string> => {
  const key = createHash("sha256").update(id).digest("hex").slice(0, 32);
  const row = {
    venture, action_id: id, status_key: key, target: clean(target, 240), effect: clean(task, 300),
    cost: "See the preview", executor: "founder", preview: clean(`${task} ${why}`, 3000),
    expires: new Date(Date.now() + 14 * 86_400_000).toISOString().slice(0, 10),
  };
  await writeFile(`${OUTBOX}/.${key}.tmp`, JSON.stringify(row));
  await rename(`${OUTBOX}/.${key}.tmp`, `${OUTBOX}/${key}.json`);
  return key;
};

export const status = async (key: string): Promise<string> => {
  try {
    return String(JSON.parse(await readFile(`${STATUS}/${key}.json`, "utf8")).status);
  } catch (error) {
    if ((error as { code?: string }).code === "ENOENT") return "pending";
    throw error;
  }
};
