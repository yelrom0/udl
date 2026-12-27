/**
 * What the plugin reads of udl's answers: the orchestrator's own shapes, as the operations send
 * them (a JSON object each), narrowed here so a page never reads a field blind. Only what the
 * plugin draws is here; the rest stays `JsonValue` until a page needs it.
 */

import type { JsonObject, JsonValue } from "@udl/ui-sdk";
import { asArray, asDecimal, asFlag, asNumber, asObject, asText, isObject } from "./json";

/** The pull open on a task: its number, and where it is. */
export interface OpenPull {
	readonly number: number;
	readonly url: string;
}

/** A task's size (26.8), and what it is worth. */
export type Size = "S" | "M" | "L" | "XL";

/** The points a size is worth (26.8's own table). */
export const POINTS: Record<Size, number> = { S: 1, M: 3, L: 5, XL: 8 };

/** A size, or null when it is not one of the four. */
export function asSize(value: JsonValue | undefined): Size | null {
	return value === "S" || value === "M" || value === "L" || value === "XL" ? value : null;
}

/** What is known of a pull (`Link.state`): its checks and the review bot's word. */
export interface PullState {
	readonly checks?: string;
	readonly review?: string;
	readonly unverified?: string;
}

/** One task in a merge list (28.3). */
export interface MergeRow {
	/** The project its task is in (the list it came from: a key is only unique within one). */
	readonly project: string;
	readonly task: string;
	readonly feature: string;
	readonly title: string;
	readonly number: number;
	/** The GitHub repository it is in (`owner/name`): what a merge is confirmed by. */
	readonly repo: string;
	readonly url: string;
	readonly sha: string;
	/** How its pull's checks are: pass, fail, pending or none. */
	readonly checks: string;
	/** What its pull's review says: approve, changes, commented or none. */
	readonly review: string;
	/** Who merged it (a done row's; empty for one not merged). */
	readonly merged_by: string;
	readonly state: string;
	readonly blockers: readonly string[];
	/** The tasks that needed it (what followed a merge: they rebase and push again). */
	readonly followed: readonly string[];
	readonly merger: string | null;
	/** Guard files this task's push changed (it changes its own checks). */
	readonly guard_files: readonly string[];
}

/** A project's merge list: ready, coming, held, and what merged lately. */
export interface MergeList {
	readonly project: string;
	readonly auto_merge: boolean;
	readonly merger: string | null;
	readonly ready: readonly MergeRow[];
	readonly coming: readonly MergeRow[];
	readonly held: readonly MergeRow[];
	readonly done: readonly MergeRow[];
}

/** A question an agent asked (28.1). */
export interface Question {
	readonly key: string;
	readonly project: string;
	readonly title: string;
	readonly text: string;
	readonly asked_by: string;
	readonly to: string;
	readonly state: string;
	readonly task: string | null;
	readonly options: readonly string[];
	readonly blocking: boolean;
	/** What was answered, by whom, and what was done instead when it was closed unanswered. */
	readonly answer: string | null;
	readonly answered_by: string | null;
	readonly outcome: string | null;
	readonly escalated: boolean;
}

/** One thing said on a question's thread (28.1). */
export interface Message {
	readonly text: string;
	readonly author: string;
	readonly at: string;
}

/** A question with its thread and what it names (`orch_get_question`, 28.1). */
export interface QuestionThread {
	readonly question: Question;
	readonly thread: readonly Message[];
	readonly tasks: readonly string[];
	readonly features: readonly string[];
	readonly notes: readonly Note[];
}

/** What only a person can do (28.2). */
export interface Action {
	readonly key: string;
	readonly title: string;
	readonly text: string;
	readonly when: string;
	readonly after: string | null;
	readonly task: string | null;
	readonly agent: string | null;
	readonly assignee: string;
	readonly notes: readonly Note[];
}

/** What an agent is doing, in a line (28.4's inbox strip). */
export interface AgentLine {
	readonly name: string;
	readonly title: string;
	readonly role: string;
	readonly state: string;
	readonly task: string | null;
	readonly line: string;
	/** The model it is on now (44.2). */
	readonly current_model: string;
	/** The model it switched from, when its session is on another model (44.2). */
	readonly switched_from: string;
	/** The models that are out for it now, earliest back first (44.2). */
	readonly outages: readonly ModelOutage[];
	/** When every model it may use is out, the earliest time one is back (44.2); null when at
	 * least one is usable. */
	readonly models_out_until: string | null;
}

/** The inbox: what waits on a person, in one answer (28.4). */
export interface Inbox {
	readonly project: string;
	readonly who: "me" | "all";
	readonly merge: MergeList;
	readonly questions: readonly Question[];
	readonly actions: readonly Action[];
	readonly agents: readonly AgentLine[];
	readonly answers: readonly MentionAnswer[];
	readonly updated_at: string;
}

/** A feature: a part of a project's work (26.2). */
export interface Feature {
	readonly key: string;
	readonly project: string;
	readonly title: string;
	readonly status: string;
}

/** A task: one piece of a feature (26.3, 26.8). */
export interface Task {
	readonly key: string;
	/** The project it is in (a task's key is only unique within one). */
	readonly project: string;
	readonly feature: string;
	readonly title: string;
	readonly state: string;
	readonly assignee: string | null;
	readonly size: Size | null;
	readonly tags: readonly string[];
	readonly needs: readonly string[];
	readonly spec: string;
	/** Why it is held (built now, merged later), or null. */
	readonly hold: string | null;
	readonly blocked_on: string | null;
	readonly repo: string;
	readonly branch: string;
	readonly worktree: string;
	readonly task_kind: string;
}

/** Every state a task is in (26.3's Concepts table), in the order a person reads them. */
export const STATES: readonly string[] = [
	"open",
	"queued",
	"in_progress",
	"blocked",
	"ready",
	"merged",
	"done",
	"moved",
	"cancelled",
];

/** The states a person may move a task to: every one but the one it is in (a person moves a
 * task anywhere; the table's rules are for the agents). */
export function movesFrom(state: string): readonly string[] {
	return STATES.filter((one) => one !== state);
}

/** A note on a feature or a task (26.5), as an operation sends it. */
export interface Mention {
	readonly kind: string;
	readonly runner?: string | null;
	readonly provider?: string | null;
	readonly host?: string | null;
	readonly model: string;
}

export interface Mentionable {
	readonly name: string;
	readonly kind: string;
	readonly runner?: string | null;
	readonly provider?: string | null;
	readonly host?: string | null;
	readonly model: string;
	readonly costs_money: boolean | null;
}

/** One model asked by a note, and where its answer is (66.2). */
export interface MentionRun {
	readonly id: string;
	readonly note: string;
	readonly project: string;
	readonly owner_kind: string;
	readonly owner_key: string;
	readonly model: Mention;
	readonly name: string;
	readonly state: string;
	readonly asked_by: string;
	readonly started_at: string;
	readonly answered_at: string | null;
	readonly ended_at: string | null;
	readonly error: string;
	readonly answer_note: string | null;
	readonly tokens_in: number | null;
	readonly tokens_out: number | null;
	readonly cost_usd: string | null;
}

/** An answer waiting in the inbox (66.2). */
export interface MentionAnswer {
	readonly run: string;
	readonly note: string;
	readonly answer_note: string | null;
	readonly project: string;
	readonly owner_kind: string;
	readonly owner_key: string;
	readonly name: string;
	readonly at: string;
}

export interface Note {
	readonly id?: string | null;
	readonly at: string;
	readonly author: string;
	readonly note_kind: string;
	readonly text: string;
	readonly reply_to?: string | null;
	readonly mentions?: readonly Mention[];
	readonly asked_by?: string;
	readonly runs?: readonly MentionRun[];
}

/** A typed pointer from a feature or a task to something else (26.4). */
export interface Link {
	readonly link_kind: string;
	readonly url: string;
	readonly title: string;
	readonly state: PullState;
}

/** What a feature's or a project's tasks come to, in points (26.8) and in tasks (45.19). */
export interface Totals {
	readonly points: number;
	readonly points_merged: number;
	readonly points_ready: number;
	/** How many tasks it has, or null when an older udl sent no task counts. */
	readonly tasks: number | null;
	readonly tasks_merged: number;
	/** How many of its tasks have no size yet. */
	readonly unsized: number;
}

/** A feature, with what hangs on it: its spec, its tasks, its links, its notes, its totals. */
export interface FeatureInfo {
	readonly feature: Feature;
	readonly spec: string;
	readonly status: string;
	readonly totals: Totals;
	readonly tasks: readonly Task[];
	readonly links: readonly Link[];
	readonly notes: readonly Note[];
}

/** A task, with what hangs on it: its feature, its links, its notes, its questions, and the
 * tasks that wait on it. */
export interface TaskInfo {
	readonly task: Task;
	readonly feature: Feature | null;
	readonly links: readonly Link[];
	readonly notes: readonly Note[];
	readonly questions: readonly Question[];
	readonly unblocks: readonly string[];
	readonly last_push: LastPush | null;
}

/** One guard of a task's last push (62.4). */
export interface PushGuard {
	readonly name: string;
	readonly title: string;
	readonly state: string;
	readonly required: boolean;
	readonly exit_code: number | null;
	readonly seconds: number | null;
	readonly why: string;
	readonly used_again: boolean;
	readonly output: string;
}

/** A task's newest push job and its guards (62.4). */
export interface LastPush {
	readonly job: string;
	readonly state: string;
	readonly guard_files: readonly string[];
	readonly guards: readonly PushGuard[];
}

/** What a task is expected to take, and what it has taken (27.10). */
export interface Estimate {
	readonly size: Size | null;
	readonly estimate: string | null;
	readonly worked: string;
}

/** One of the review bot's items, as udl reads it out of the bot's comment (27.6). */
export interface ReviewItem {
	/** Its number in the comment (`1`, or empty for a row without one). */
	readonly number: string;
	/** Where it is; anything but `fixed` keeps the pull from being ready. */
	readonly status: string;
	readonly text: string;
}

/** Whether a task's pull may be merged, and what it waits on (27.6). */
export interface Readiness {
	readonly ready: boolean;
	readonly held: boolean;
	readonly blockers: readonly string[];
	readonly pending: readonly string[];
	readonly open_items: readonly ReviewItem[];
	readonly waited: number;
}

/** The session a task is in (27.7), as an agent's own answer names it. */
export interface TaskSession {
	readonly agent: string;
	readonly id: string;
	readonly state: string;
}

/** A task on an agent's queue, as `orch_list_agents` sends it (29.4). */
export interface QueueEntry {
	readonly key: string;
	/** The project its task is in (a key is only unique within one). */
	readonly project: string;
	readonly feature: string;
	readonly title: string;
	readonly state: string;
	readonly position: number | null;
}

/** An agent, as the board shows it (27.1, 29.4): what it is, what it is doing, its queue, and
 * the agents that report to it. */
export interface Agent {
	readonly name: string;
	readonly title: string;
	readonly role: string;
	readonly status: string;
	readonly model: string;
	readonly current_model: string;
	readonly switched_from: string;
	readonly outages: readonly ModelOutage[];
	readonly queue: readonly QueueEntry[];
	readonly reports: readonly string[];
}

/** A task suggested next, with the agent it suits and why (27.4, 29.4). */
export interface Suggestion {
	readonly task: string;
	readonly title: string;
	readonly feature: string;
	readonly agent: string;
	readonly score: number;
	readonly reasons: readonly string[];
	/** The task whose branch it stacks on, when its need is `ready` and not merged yet. */
	readonly stack_on: string | null;
}

/** A feature's points and tasks, as `orch_progress` sends them (27.10, 45.19): its bar, per
 * Q-8. `tasks` is null for an answer from an older udl that sent no task counts. */
export interface FeaturePoints {
	readonly key: string;
	readonly points: number;
	readonly merged: number;
	readonly tasks: number | null;
	readonly tasks_merged: number;
	readonly unsized: number;
}

/** What the words and the bar of a feature's (or a project's) progress read. */
export interface ProgressCount {
	/** How many tasks it has, or null when an older udl sent no task counts. */
	readonly tasks: number | null;
	readonly tasks_merged: number;
	/** How many of its tasks have no size yet. */
	readonly unsized: number;
	readonly points: number;
	readonly merged: number;
}

/**
 * What a feature's progress says, in words (45.19): the points when every task has a size,
 * the tasks when any has none (and how many have none when some do), and `No tasks yet` when
 * it has none. An answer without task counts (an older udl) says the points, or nothing when
 * there are none (the progress is not known yet).
 */
export function progressWords(one: ProgressCount): string | null {
	if (one.tasks === null) {
		return one.points === 0 ? null : `${one.merged} of ${one.points} points`;
	}
	if (one.tasks === 0) {
		return "No tasks yet";
	}
	if (one.unsized === 0) {
		return `${one.merged} of ${one.points} points`;
	}
	const tasks = `${one.tasks_merged} of ${one.tasks} task${one.tasks === 1 ? "" : "s"}`;
	return one.unsized === one.tasks ? tasks : `${tasks} · ${one.unsized} without a size`;
}

/** What a progress bar spans: its value and its maximum. */
export interface ProgressSpan {
	readonly value: number;
	readonly max: number;
}

/** A feature's bar (45.19): by points when every task has a size, else by tasks; null when it
 * has no tasks (or an older udl sent nothing to span). */
export function progressBar(one: ProgressCount): ProgressSpan | null {
	if (one.tasks !== null && one.tasks > 0 && one.unsized > 0) {
		return { value: one.tasks_merged, max: one.tasks };
	}
	if (one.points > 0) {
		return { value: one.merged, max: one.points };
	}
	return null;
}

/** What a point costs a model, as `orch_progress` sends it (27.10): an agent's column's hours. */
export interface ModelRate {
	readonly model: string;
	readonly hours_per_point: number;
}

/** The board's share of a project's progress (27.10). */
export interface Progress {
	readonly features: readonly FeaturePoints[];
	readonly models: readonly ModelRate[];
}

/** What the board reads: features, tasks, agents, suggestions, the merge list and progress. */
export interface Board {
	readonly project: string;
	readonly features: readonly Feature[];
	readonly tasks: readonly Task[];
	readonly agents: readonly Agent[];
	readonly suggestions: readonly Suggestion[];
	readonly merge: MergeList;
	readonly progress: Progress;
}

/** What a session has used and where it got to, as an agent's own answer carries it (27.9). */
export interface SessionSummary {
	readonly id: string;
	readonly task: string;
	readonly state: string;
	readonly turns: number;
	readonly tokens_in: number;
	readonly tokens_out: number;
	readonly cost: number | null;
	readonly last_text: string;
	/** The sign-in this session belongs to (62.12). */
	readonly sign_in: string;
}

/** One thing a session's runner said, as its transcript holds it (27.9's `AnAgentEvent`). */
export interface Spoken {
	/** The turn it happened in (0: before the first one). */
	readonly turn: number;
	/** When it was stored. */
	readonly at: string;
	/** Which of the runner's events it is (`text_delta`, `tool_started`, `usage`, …). */
	readonly kind: string;
	/** What it said, for the kinds that say something. */
	readonly text: string;
	/** The tool's name, for a tool's events. */
	readonly name: string;
	/** What a tool is doing, in a line. */
	readonly summary: string;
	/** Whether a tool that ended worked (null: it is not a tool's end). */
	readonly ok: boolean | null;
	/** What a turn's usage cost, when the harness said. */
	readonly cost: number | null;
	readonly tokens_in: number;
	readonly tokens_out: number;
	/** How a turn ended, for `turn_ended`. */
	readonly reason: string;
	/** What a failed or a limited runner said (`runner_failed`, `runner_limited`). */
	readonly message: string;
	/** When a limited runner's quota is back, if it said (`runner_limited`). */
	readonly until: string | null;
}

/** The harness's own session: the runner, its id, the folder and the host. */
export interface SessionRef {
	readonly runner: string;
	readonly id: string;
	readonly cwd: string;
	readonly host: string;
}

/** A session with its transcript, as `orch_get_session` answers it. */
export interface Session extends SessionSummary {
	readonly agent: string;
	readonly created_at: string;
	readonly limited_until: string | null;
	readonly ref: SessionRef;
	/** How many events its transcript has (`events` is the page). */
	readonly total: number;
	readonly events: readonly Spoken[];
}

/** A permission a chat's harness asked for, and where it got to (27.11). */
export interface ChatPermission {
	/** Its id (what `orch_chat_permission` takes). */
	readonly id: string;
	/** The tool it wants (`Bash`, `Edit`, …). */
	readonly tool: string;
	/** What it wants to use it on, as the harness asked. */
	readonly input: JsonObject;
	/** `pending`, `allowed` or `denied`. */
	readonly state: string;
	/** Why it was denied, when the person said why. */
	readonly message: string;
	/** Whether the person allowed this tool for the rest of the chat. */
	readonly allowed_for_chat: boolean;
	readonly asked_at: string;
}

/** What a comment chat belongs to (66.3): the item, the note and a quoted line. */
export interface ChatAbout {
	readonly item: string;
	readonly note: string | null;
	readonly quote: string;
}

/** A person's chat with their own harness (27.11), as `orch_chat_get` answers it. */
export interface Chat {
	readonly id: string;
	/** Whose it is (`user:<name>`). */
	readonly owner: string;
	/** The harness it is in (`claude-code`). */
	readonly runner: string;
	/** The AI provider it uses instead of a harness (empty for a harness). */
	readonly provider: string;
	/** What the chat belongs to (null: no item). */
	readonly about: ChatAbout | null;
	/** The model it was asked for (empty: the harness's own default). */
	readonly model: string;
	readonly permission_mode: string;
	readonly host: string;
	/** Which sign-in of its harness it uses (62.12). */
	readonly sign_in: string;
	readonly directory: string;
	/** `starting`, `running`, `idle`, `limited`, `failed` or `ended`. */
	readonly state: string;
	readonly title: string;
	readonly turns: number;
	readonly tokens_in: number;
	readonly tokens_out: number;
	readonly cost: number | null;
	readonly last_error: string;
	readonly last_text: string;
	/** How many things the person said are queued for the next turns. */
	readonly pending: number;
	readonly created_at: string;
	readonly updated_at: string;
	/** What its harness is waiting on, if it is waiting on one. */
	readonly permission: ChatPermission | null;
	/** Its transcript (a page of it, oldest first). */
	readonly events: readonly Spoken[];
	readonly total: number;
}

/** What a manager may do for its reports (O-D10): each power is off until it is given. */
export interface Powers {
	readonly assign: boolean;
	readonly answer: boolean;
	readonly review: boolean;
	readonly plan: boolean;
	readonly agents: boolean;
}

/** An agent, as its own page and its editor read it (27.9). */
export interface AgentDetail {
	readonly name: string;
	readonly title: string;
	readonly runner: string;
	readonly model: string;
	readonly fallbacks: readonly string[];
	readonly sign_ins: readonly string[];
	readonly host: string;
	readonly role: string;
	/** The agent it reports to (null: the humans). */
	readonly manager: string | null;
	readonly manages: Powers;
	readonly projects: readonly string[];
	readonly brief: string;
	readonly max_nudges: number;
	readonly max_open_tasks: number;
	readonly enabled: boolean;
	readonly paused: boolean;
	/** Who made it: `user:alice`, `agent:boss`, `chat:…` or `automation:name`. */
	readonly made_by: string;
}

/** One model an agent cannot use now (44.1): what is out, and when it may be back. */
export interface ModelOutage {
	readonly model: string;
	readonly until: string;
	readonly why: string;
	readonly since: string;
}

/** What to say when an agent is on another model (44.2): `instead of <first choice> until
 * <time>`, with the time it comes back when the first choice is still out. */
export function switchedNote(
	current: string,
	primary: string,
	outages: readonly ModelOutage[],
): string {
	if (current === "" || current === primary) {
		return "";
	}
	const first = primary === "" ? "its first choice" : primary;
	const outage = outages.find((one) => one.model === primary);
	return outage === undefined
		? `instead of ${first}`
		: `instead of ${first} until ${new Date(outage.until).toLocaleString()}`;
}

/** What an open task of an agent waits for (63.5). */
export type WaitFor = "tests" | "ci" | "bot" | "manager" | "answer" | "limit";

/** One task an agent holds (63.5): what it is doing or waiting for, since when, and what it waits on. */
export interface OpenTask {
	readonly project: string;
	readonly key: string;
	readonly title: string;
	/** `working`, `waiting`, `set_aside` or `idle`. */
	readonly state: string;
	readonly waits_for: WaitFor | null;
	readonly since: string | null;
	readonly job: string | null;
	readonly pull: string | null;
	readonly stacked_on: string | null;
}

/** An agent, with what its page draws: its status, its session, its queue and its reports. */
export interface AgentInfo {
	readonly agent: AgentDetail;
	readonly status: string;
	readonly session: SessionSummary | null;
	readonly queue: readonly QueueEntry[];
	/** Its open tasks, in udl's order (63.5). */
	readonly open: readonly OpenTask[];
	/** How many open tasks it may hold at once (`max_open_tasks`). */
	readonly limit: number;
	readonly reports: readonly string[];
	/** What it has left, in one line (27.14); empty for an agent with nothing to measure. */
	readonly usage: string;
	/** The model it is on now: its session's, or its first choice when it has none (44.2). */
	readonly current_model: string;
	/** The model it switched from, when its session is on another model (44.2). */
	readonly switched_from: string;
	/** The models that are out for it now, earliest back first (44.2). */
	readonly outages: readonly ModelOutage[];
	/** The sign-in its current session uses (62.12). */
	readonly sign_in: string;
	/** The sign-ins it may use, in order (62.12). */
	readonly sign_ins: readonly string[];
	/** Whether the caller may use this agent as `like` (62.14). */
	readonly can_like: boolean;
	/** Whether the caller may pause, edit, delete or issue a token for it. */
	readonly can_control: boolean;
}

/** What a provider key has left, as its provider says (27.14's `KeyUsage`): never the key. */
export interface KeyUsage {
	readonly spent: number | null;
	readonly limit: number | null;
	readonly left: number | null;
	readonly spent_today: number | null;
	readonly free_tier: boolean | null;
}

/** A free model's allowance today (27.14's `FreeUsage`): the account's, shared by its agents. */
export interface FreeUsage {
	readonly requests_today: number;
	readonly allowance: number;
	readonly left: number;
	readonly resets_at: string;
}

/** What one agent has left (27.14's `AgentUsage`): its key's money, or its free allowance. */
export interface AgentUsage {
	readonly agent: string;
	readonly runner: string;
	/** The sign-in its current session uses (62.12). */
	readonly sign_in?: string;
	readonly model: string;
	readonly paid: KeyUsage | null;
	readonly free: FreeUsage | null;
	readonly requests_today: number;
	readonly tokens_in: number;
	readonly tokens_out: number;
	readonly cost: number | null;
	readonly limited_until: string | null;
	/** Where it is: `ok`, `low` (under a tenth left) or `out`. */
	readonly state: string;
	/** Why its provider could not be read, with where to set its key (null: it could be). */
	readonly problem: string | null;
}

/** A model a harness can run on a host, as `orch_list_runners` sends it (25.11). */
export interface RunnerModel {
	readonly id: string;
	readonly name: string;
}

/** One sign-in of a harness on a host (62.12): its name, account, plan and state. */
export interface SignInState {
	readonly name: string;
	readonly folder: string;
	readonly default: boolean;
	readonly signed_in: boolean;
	readonly account: string | null;
	readonly plan: string | null;
	readonly problems: readonly string[];
	readonly agents: readonly string[];
}

/** One sign-in of a harness, as a chat offers it (62.12, 62.19). */
export interface RunnerSignIn {
	readonly name: string;
	readonly signed_in: boolean;
}

/** A harness on a host: whether it is there, signed in, and what it can run. */
export interface Runner {
	readonly host: string;
	readonly runner: string;
	readonly installed: boolean;
	/** Whether any of its sign-ins on this host is signed in (62.12, 62.19). */
	readonly signed_in: boolean;
	readonly version: string;
	readonly models: readonly RunnerModel[];
	/** The sign-ins this harness has on this host that the person may use (62.12, 62.19). */
	readonly sign_ins: readonly RunnerSignIn[];
	/** What the harness's own doctor says is wrong, or why it could not be asked. */
	readonly problems: readonly string[];
}

/** One row of a merge list, as the operation sends it. */
function mergeRowOf(value: JsonValue, project: string): MergeRow {
	const row = asObject(value);
	return {
		project,
		task: asText(row.task),
		feature: asText(row.feature),
		title: asText(row.title),
		number: asNumber(row.number),
		repo: asText(row.repo),
		url: asText(row.url),
		sha: asText(row.sha),
		checks: asText(row.checks),
		review: asText(row.review),
		merged_by: asText(row.merged_by),
		state: asText(row.state),
		blockers: asArray(row.blockers).map((one) => asText(one)),
		followed: asArray(row.followed).map((one) => asText(one)),
		merger: typeof row.merger === "string" ? row.merger : null,
		guard_files: asArray(row.guard_files).map((one) => asText(one)),
	};
}

/** A merge list, as `orch_merge_list` and `orch_inbox` send it. */
export function mergeListOf(value: JsonValue | undefined): MergeList {
	const list = asObject(value);
	const project = asText(list.project);
	return {
		project,
		auto_merge: asFlag(list.auto_merge),
		merger: typeof list.merger === "string" ? list.merger : null,
		ready: asArray(list.ready).map((one) => mergeRowOf(one, project)),
		coming: asArray(list.coming).map((one) => mergeRowOf(one, project)),
		held: asArray(list.held).map((one) => mergeRowOf(one, project)),
		done: asArray(list.done).map((one) => mergeRowOf(one, project)),
	};
}

/** A task a search found (29.15), as `orch_search` sends it. */
export interface Found {
	readonly key: string;
	readonly title: string;
	readonly feature: string;
	readonly state: string;
	readonly tags: readonly string[];
}

/** A found task, from what the operation answered. */
export function foundOf(value: JsonValue): Found {
	const one = asObject(value);
	return {
		key: asText(one.key),
		title: asText(one.title),
		feature: asText(one.feature),
		state: asText(one.state),
		tags: asArray(one.tags).map((tag) => asText(tag)),
	};
}

/** A question, as `orch_list_questions` and `orch_inbox` send it. */
export function questionOf(value: JsonValue): Question {
	const one = asObject(value);
	return {
		key: asText(one.key),
		project: asText(one.project),
		title: asText(one.title),
		text: asText(one.text),
		asked_by: asText(one.asked_by),
		to: asText(one.to),
		state: asText(one.state),
		task: typeof one.task === "string" ? one.task : null,
		options: asArray(one.options).map((option) => asText(option)),
		blocking: asFlag(one.blocking),
		answer: typeof one.answer === "string" ? one.answer : null,
		answered_by: typeof one.answered_by === "string" ? one.answered_by : null,
		outcome: typeof one.outcome === "string" ? one.outcome : null,
		escalated: asFlag(one.escalated),
	};
}

/** A question with everything about it, as `orch_get_question` answers it. */
export function questionThreadOf(value: JsonValue | undefined): QuestionThread {
	const one = asObject(value);
	return {
		question: questionOf(one.question ?? null),
		thread: asArray(one.thread).map(messageOf),
		tasks: asArray(one.tasks).map((task) => asText(task)),
		features: asArray(one.features).map((feature) => asText(feature)),
		notes: asArray(one.notes).map(noteOf),
	};
}

/** One thing said on a thread, as `orch_get_question` sends it. */
function messageOf(value: JsonValue): Message {
	const one = asObject(value);
	return { text: asText(one.text), author: asText(one.author), at: asText(one.at) };
}

/** An action, as `orch_list_actions` sends it. */
function actionOf(value: JsonValue): Action {
	const one = asObject(value);
	return {
		key: asText(one.key),
		title: asText(one.title),
		text: asText(one.text),
		when: asText(one.when),
		after: typeof one.after === "string" ? one.after : null,
		task: typeof one.task === "string" ? one.task : null,
		agent: typeof one.agent === "string" ? one.agent : null,
		assignee: asText(one.assignee),
		notes: asArray(one.notes).map(noteOf),
	};
}

/** One model an agent cannot use now, as the inbox's strip sends it. */
function modelOutageOf(value: JsonValue): ModelOutage {
	const one = asObject(value);
	return {
		model: asText(one.model),
		until: asText(one.until),
		why: asText(one.why),
		since: asText(one.since),
	};
}

/** An agent's line, as the inbox's strip sends it. */
function agentLineOf(value: JsonValue): AgentLine {
	const one = asObject(value);
	return {
		name: asText(one.name),
		title: asText(one.title),
		role: asText(one.role),
		state: asText(one.state),
		task: typeof one.task === "string" ? one.task : null,
		line: asText(one.line),
		current_model: asText(one.current_model),
		switched_from: asText(one.switched_from),
		outages: asArray(one.outages).map(modelOutageOf),
		models_out_until:
			typeof one.models_out_until === "string" && one.models_out_until !== ""
				? one.models_out_until
				: null,
	};
}

/** The inbox, as `orch_inbox` answers it. */
export function inboxOf(value: JsonValue | undefined): Inbox {
	const inbox = asObject(value);
	return {
		project: asText(inbox.project),
		who: inbox.who === "all" ? "all" : "me",
		merge: mergeListOf(inbox.merge),
		questions: asArray(inbox.questions).map(questionOf),
		actions: asArray(inbox.actions).map(actionOf),
		agents: asArray(inbox.agents).map(agentLineOf),
		answers: asArray(inbox.answers).map(mentionAnswerOf),
		updated_at: asText(inbox.updated_at),
	};
}

/** An answer waiting in the inbox, as `orch_inbox` sends it. */
function mentionAnswerOf(value: JsonValue): MentionAnswer {
	const one = asObject(value);
	return {
		run: asText(one.run),
		note: asText(one.note),
		answer_note: typeof one.answer_note === "string" ? one.answer_note : null,
		project: asText(one.project),
		owner_kind: asText(one.owner_kind),
		owner_key: asText(one.owner_key),
		name: asText(one.name),
		at: asText(one.at),
	};
}

/** One mention run, as a note's answer sends it. */
function mentionRunOf(value: JsonValue): MentionRun {
	const one = asObject(value);
	const rawModel = asObject(one.model);
	return {
		id: asText(one.id),
		note: asText(one.note),
		project: asText(one.project),
		owner_kind: asText(one.owner_kind),
		owner_key: asText(one.owner_key),
		model: {
			kind: asText(rawModel.kind, "model"),
			runner: typeof rawModel.runner === "string" ? rawModel.runner : null,
			provider: typeof rawModel.provider === "string" ? rawModel.provider : null,
			host: typeof rawModel.host === "string" ? rawModel.host : null,
			model: asText(rawModel.model),
		},
		name: asText(one.name),
		state: asText(one.state),
		asked_by: asText(one.asked_by),
		started_at: asText(one.started_at),
		answered_at: typeof one.answered_at === "string" ? one.answered_at : null,
		ended_at: typeof one.ended_at === "string" ? one.ended_at : null,
		error: asText(one.error),
		answer_note: typeof one.answer_note === "string" ? one.answer_note : null,
		tokens_in: typeof one.tokens_in === "number" ? one.tokens_in : null,
		tokens_out: typeof one.tokens_out === "number" ? one.tokens_out : null,
		cost_usd: typeof one.cost_usd === "string" ? one.cost_usd : null,
	};
}

/** A feature, as `orch_list_features` and a feature's page send it. */
function featureOf(value: JsonValue | undefined): Feature {
	const one = asObject(value);
	return {
		key: asText(one.key),
		project: asText(one.project),
		title: asText(one.title),
		status: asText(one.status),
	};
}

/** A task, as `orch_list_tasks` sends it. */
function taskOf(value: JsonValue | undefined): Task {
	const one = asObject(value);
	return {
		key: asText(one.key),
		project: asText(one.project),
		feature: asText(one.feature),
		title: asText(one.title),
		state: asText(one.state),
		assignee: typeof one.assignee === "string" ? one.assignee : null,
		size: asSize(one.size),
		tags: asArray(one.tags).map((tag) => asText(tag)),
		needs: asArray(one.needs).map((need) => asText(need)),
		spec: asText(one.spec),
		hold: typeof one.hold === "string" && one.hold !== "" ? one.hold : null,
		blocked_on: typeof one.blocked_on === "string" ? one.blocked_on : null,
		repo: asText(one.repo),
		branch: asText(one.branch),
		worktree: asText(one.worktree),
		task_kind: asText(one.task_kind),
	};
}

/** A task on a queue, as `AgentInfo.queue` sends it. */
function queueEntryOf(value: JsonValue): QueueEntry {
	const one = asObject(value);
	return {
		key: asText(one.key),
		project: asText(one.project),
		feature: asText(one.feature),
		title: asText(one.title),
		state: asText(one.state),
		position: typeof one.position === "number" ? one.position : null,
	};
}

/** An agent, as `orch_list_agents` sends it (its `AgentInfo`, narrowed to what the board shows). */
function agentOf(value: JsonValue): Agent {
	const info = asObject(value);
	const agent = asObject(info.agent);
	return {
		name: asText(agent.name),
		title: asText(agent.title),
		role: asText(agent.role),
		status: asText(info.status),
		model: asText(agent.model),
		current_model: asText(info.current_model),
		switched_from: asText(info.switched_from),
		outages: asArray(info.outages).map(modelOutageOf),
		queue: asArray(info.queue).map(queueEntryOf),
		reports: asArray(info.reports).map((one) => asText(one)),
	};
}

/** A task count from an answer, or null when an older udl sent none. */
function asCount(value: JsonValue | undefined): number | null {
	return typeof value === "number" ? value : null;
}

/** A feature's points, as `orch_progress` sends them. */
function featurePointsOf(value: JsonValue): FeaturePoints {
	const one = asObject(value);
	return {
		key: asText(one.key),
		points: asNumber(one.points),
		merged: asNumber(one.merged),
		tasks: asCount(one.tasks),
		tasks_merged: asNumber(one.tasks_merged),
		unsized: asNumber(one.unsized),
	};
}

/** What a point costs a model, as `orch_progress` sends it. */
function modelRateOf(value: JsonValue): ModelRate {
	const one = asObject(value);
	return {
		model: asText(one.model),
		hours_per_point: asNumber(asObject(one.hours_per_point).hours),
	};
}

/** The board's share of a project's progress, as `orch_progress` sends it. */
export function progressOf(value: JsonValue | undefined): Progress {
	const progress = asObject(value);
	return {
		features: asArray(progress.features).map(featurePointsOf),
		models: asArray(progress.models).map(modelRateOf),
	};
}

/** One day of the burn-up, as `orch_progress` sends it (27.10). */
export interface SeriesPoint {
	/** The day, `YYYY-MM-DD`. */
	readonly day: string;
	/** The scope's points at its end. */
	readonly points: number;
	/** The points merged in it. */
	readonly merged: number;
}

/** When the work is done, and the spread around it (27.10). */
export interface Forecast {
	/** When the last agent finishes, at its own rate. */
	readonly likely: string;
	/** The earliest it could be done (the spread's 25th percentile). */
	readonly early: string;
	/** The latest (its 75th). */
	readonly late: string;
	/** The tasks left out of it, because nobody sized them. */
	readonly unsized: number;
}

/** One feature's tasks, points and its own forecast (27.10, 45.19). */
export interface FeatureProgress {
	readonly key: string;
	readonly title: string;
	readonly points: number;
	readonly merged: number;
	/** How many tasks it has (null: an older udl sent no task counts). */
	readonly tasks: number | null;
	readonly tasks_merged: number;
	readonly unsized: number;
	/** When what is left of it is done (null: nothing sized is left, or nobody works on it). */
	readonly forecast: Forecast | null;
}

/** One model's work, as the progress page shows it (27.10). */
export interface ModelRow {
	/** The model, as its runner was given it. */
	readonly model: string;
	/** The runner that runs it. */
	readonly runner: string;
	/** How many merged, sized tasks its rate is learned from. */
	readonly tasks: number;
	/** What a point costs it, in hours. */
	readonly hours_per_point: number;
	/** Which rate answered: its own, its project's, or an hour a point. */
	readonly rate_source: string;
	/** What each size came to, in hours. */
	readonly hours_per_size: Readonly<Record<string, number>>;
}

/** A merged, sized task: what it was estimated at, and what it took (27.10). */
export interface RecentTask {
	readonly key: string;
	readonly title: string;
	readonly size: string;
	/** Its size's hours, as an ISO 8601 duration (`PT4H24M`). */
	readonly estimate: string;
	/** Its working time, as an ISO 8601 duration. */
	readonly actual: string;
}

/** A forecast, as `orch_progress` sends it, or one that says nothing. */
function forecastOf(value: JsonValue | undefined): Forecast {
	const one = asObject(value);
	return {
		likely: asText(one.likely),
		early: asText(one.early),
		late: asText(one.late),
		unsized: asNumber(one.unsized),
	};
}

/** One day of the burn-up, as `orch_progress` sends it. */
function seriesPointOf(value: JsonValue): SeriesPoint {
	const one = asObject(value);
	return { day: asText(one.day), points: asNumber(one.points), merged: asNumber(one.merged) };
}

/** One feature's points and forecast, as `orch_progress` sends them. */
function featureProgressOf(value: JsonValue): FeatureProgress {
	const one = asObject(value);
	return {
		key: asText(one.key),
		title: asText(one.title),
		points: asNumber(one.points),
		merged: asNumber(one.merged),
		tasks: asCount(one.tasks),
		tasks_merged: asNumber(one.tasks_merged),
		unsized: asNumber(one.unsized),
		forecast: isObject(one.forecast) ? forecastOf(one.forecast) : null,
	};
}

/** One model's learned hours, as `orch_progress` sends them. */
function modelRowOf(value: JsonValue): ModelRow {
	const one = asObject(value);
	const rate = asObject(one.hours_per_point);
	const sizes: Record<string, number> = {};
	for (const [size, hours] of Object.entries(asObject(one.hours_per_size))) {
		sizes[size] = asNumber(hours);
	}
	return {
		model: asText(one.model),
		runner: asText(one.runner),
		tasks: asNumber(one.tasks),
		hours_per_point: asNumber(rate.hours),
		rate_source: asText(rate.source),
		hours_per_size: sizes,
	};
}

/** A merged, sized task, as `orch_progress` sends it. */
function recentTaskOf(value: JsonValue): RecentTask {
	const one = asObject(value);
	return {
		key: asText(one.key),
		title: asText(one.title),
		size: asText(one.size),
		estimate: asText(one.estimate),
		actual: asText(one.actual),
	};
}

/** One sized task merged on a day, as `orch_progress`'s day list sends it (45.5). */
export interface DayTask {
	readonly key: string;
	readonly title: string;
	readonly feature: string;
	readonly size: Size | null;
	readonly points: number;
	readonly merged_at: string;
}

/** The tasks merged on the day asked for (45.5). */
export interface DayProgress {
	readonly day: string;
	readonly points: number;
	readonly tasks: readonly DayTask[];
}

/** How many tasks a project has, in all and in each state (45.24). */
export interface TaskCounts {
	readonly total: number;
	readonly by_state: Readonly<Record<string, number>>;
}

/** A project's progress (27.10), as `orch_progress` sends it. */
export interface ProgressReport {
	readonly project: string;
	readonly series: readonly SeriesPoint[];
	/** The whole scope: every sized task's points, merged or not. */
	readonly points: number;
	/** The points merged, all of them (not only those the series' days hold). */
	readonly merged: number;
	/** The points merged a day over the last seven. */
	readonly pace: number;
	/** When the work is done (null: nothing is left, or nobody works on it). */
	readonly forecast: Forecast | null;
	/** How many tasks it has, in all and in each state (null: an older udl did not say). */
	readonly tasks?: TaskCounts | null;
	readonly features: readonly FeatureProgress[];
	readonly models: readonly ModelRow[];
	readonly recent: readonly RecentTask[];
	/** The median of actual ÷ estimated over them. */
	readonly estimate_ratio: number;
}

/** One day's task, as `orch_progress` sends it. */
function dayTaskOf(value: JsonValue): DayTask {
	const one = asObject(value);
	return {
		key: asText(one.key),
		title: asText(one.title),
		feature: asText(one.feature),
		size: asSize(one.size),
		points: asNumber(one.points),
		merged_at: asText(one.merged_at),
	};
}

/** A day's list, as `orch_progress_day` sends it (45.5). */
export function dayProgressOf(value: JsonValue | undefined): DayProgress {
	const one = asObject(value);
	return {
		day: asText(one.day),
		points: asNumber(one.points),
		tasks: asArray(one.tasks).map(dayTaskOf),
	};
}

/** How many tasks a project has, or null when an older udl did not say. */
function taskCountsOf(value: JsonValue | undefined): TaskCounts | null {
	if (!isObject(value)) {
		return null;
	}
	const counts: Record<string, number> = {};
	for (const [state, count] of Object.entries(asObject(value.by_state))) {
		counts[state] = asNumber(count);
	}
	return { total: asNumber(value.total), by_state: counts };
}

/** A project's progress (27.10), as `orch_progress` sends it. */
export function progressReportOf(value: JsonValue | undefined): ProgressReport {
	const progress = asObject(value);
	return {
		project: asText(progress.project),
		series: asArray(progress.series).map(seriesPointOf),
		points: asNumber(progress.points),
		merged: asNumber(progress.merged),
		pace: asNumber(progress.pace),
		forecast: isObject(progress.forecast) ? forecastOf(progress.forecast) : null,
		tasks: taskCountsOf(progress.tasks),
		features: asArray(progress.features).map(featureProgressOf),
		models: asArray(progress.models).map(modelRowOf),
		recent: asArray(progress.recent).map(recentTaskOf),
		estimate_ratio: asNumber(progress.estimate_ratio),
	};
}

/** A suggestion, as `orch_suggest` sends it. */
function suggestionOf(value: JsonValue): Suggestion {
	const one = asObject(value);
	return {
		task: asText(one.task),
		title: asText(one.title),
		feature: asText(one.feature),
		agent: asText(one.agent),
		score: asNumber(one.score),
		reasons: asArray(one.reasons).map((reason) => asText(reason)),
		stack_on: typeof one.stack_on === "string" ? one.stack_on : null,
	};
}

/** One thing a session said, as its transcript holds it. */
function spokenOf(value: JsonValue): Spoken {
	const item = asObject(value);
	return spokenFrom(asObject(item.event), asNumber(item.turn), asText(item.at));
}

/** A session, as an agent's own answer carries it (no transcript: `sessionOf` reads that). */
function sessionSummaryOf(value: JsonValue | undefined): SessionSummary | null {
	if (value === undefined || value === null) {
		return null;
	}
	const one = asObject(value);
	return {
		id: asText(one.id),
		task: asText(one.task),
		state: asText(one.state),
		turns: asNumber(one.turns),
		tokens_in: asNumber(one.tokens_in),
		tokens_out: asNumber(one.tokens_out),
		cost: asDecimal(one.cost),
		last_text: asText(one.last_text),
		sign_in: asText(one.sign_in) === "" ? "Default" : asText(one.sign_in),
	};
}

/** A manager's powers, each off unless it is given (O-D10). */
function powersOf(value: JsonValue | undefined): Powers {
	const one = asObject(value);
	return {
		assign: asFlag(one.assign),
		answer: asFlag(one.answer),
		review: asFlag(one.review),
		plan: asFlag(one.plan),
		agents: asFlag(one.agents),
	};
}

/** An agent's own record, as `orch_get_agent` and its editor read it. */
function agentDetailOf(value: JsonValue | undefined): AgentDetail {
	const one = asObject(value);
	return {
		name: asText(one.name),
		title: asText(one.title),
		runner: asText(one.runner),
		model: asText(one.model),
		fallbacks: asArray(one.fallbacks).map((fallback) => asText(fallback)),
		sign_ins: asArray(one.sign_ins).map((signIn) => asText(signIn)),
		host: asText(one.host),
		role: asText(one.role),
		manager: typeof one.manager === "string" && one.manager !== "" ? one.manager : null,
		manages: powersOf(one.manages),
		projects: asArray(one.projects).map((name) => asText(name)),
		brief: asText(one.brief),
		max_nudges: asNumber(one.max_nudges),
		max_open_tasks: asNumber(one.max_open_tasks),
		enabled: one.enabled === undefined ? true : asFlag(one.enabled),
		paused: asFlag(one.paused),
		made_by: asText(one.made_by),
	};
}

/** An agent, as `orch_get_agent` answers it. */
/** One open task, as `orch_get_agent` and `orch_list_agents` send it (63.5). */
export function openTaskOf(value: JsonValue): OpenTask {
	const row = asObject(value);
	const wait = asText(row.waits_for);
	const waits: WaitFor | null =
		wait === "tests" ||
		wait === "ci" ||
		wait === "bot" ||
		wait === "manager" ||
		wait === "answer" ||
		wait === "limit"
			? wait
			: null;
	return {
		project: asText(row.project),
		key: asText(row.key),
		title: asText(row.title),
		state: asText(row.state),
		waits_for: waits,
		since: typeof row.since === "string" ? row.since : null,
		job: typeof row.job === "string" ? row.job : null,
		pull: typeof row.pull === "string" ? row.pull : null,
		stacked_on: typeof row.stacked_on === "string" ? row.stacked_on : null,
	};
}

export function agentInfoOf(value: JsonValue | undefined): AgentInfo {
	const info = asObject(value);
	return {
		agent: agentDetailOf(info.agent),
		status: asText(info.status),
		session: sessionSummaryOf(info.session),
		queue: asArray(info.queue).map(queueEntryOf),
		open: asArray(info.open).map(openTaskOf),
		limit: asNumber(info.limit),
		reports: asArray(info.reports).map((name) => asText(name)),
		usage: asText(info.usage),
		current_model: asText(info.current_model),
		switched_from: asText(info.switched_from),
		outages: asArray(info.outages).map(modelOutageOf),
		sign_in: asText(info.sign_in) === "" ? "Default" : asText(info.sign_in),
		sign_ins: asArray(info.sign_ins).map((name) => asText(name)),
		can_like: info.can_like === true,
		can_control: info.can_control === true,
	};
}

/** Who made an agent (62.14), with the kind's prefix taken off for showing. */
export function madeByOf(value: string): { readonly kind: string; readonly name: string } {
	const at = value.indexOf(":");
	if (at < 0) {
		return { kind: "", name: value };
	}
	return { kind: value.slice(0, at), name: value.slice(at + 1) };
}

/** One agent's usage, as `orch_usage` answers it (27.14). Its key's label is not read: it is
 * OpenRouter's masked preview of the key, not the connection's name (27.15 replaces it). */
export function usageOf(value: JsonValue | undefined): AgentUsage {
	const row = asObject(value);
	const paid = asObject(row.paid);
	const free = asObject(row.free);
	return {
		agent: asText(row.agent),
		runner: asText(row.runner),
		model: asText(row.model),
		paid: isObject(row.paid)
			? {
					spent: asDecimal(paid.spent),
					limit: asDecimal(paid.limit),
					left: asDecimal(paid.left),
					spent_today: asDecimal(paid.spent_today),
					free_tier: typeof paid.free_tier === "boolean" ? paid.free_tier : null,
				}
			: null,
		free: isObject(row.free)
			? {
					requests_today: asNumber(free.requests_today),
					allowance: asNumber(free.allowance),
					left: asNumber(free.left),
					resets_at: asText(free.resets_at),
				}
			: null,
		requests_today: asNumber(row.requests_today),
		tokens_in: asNumber(row.tokens_in),
		tokens_out: asNumber(row.tokens_out),
		cost: asDecimal(row.cost),
		limited_until: typeof row.limited_until === "string" ? row.limited_until : null,
		state: asText(row.state),
		problem: typeof row.problem === "string" && row.problem !== "" ? row.problem : null,
	};
}

/** Every agent's usage, as `orch_usage` answers them (27.14). */
export function usagesOf(value: JsonValue | undefined): AgentUsage[] {
	return asArray(asObject(value).items).map(usageOf);
}

/** Every agent, as `orch_list_agents` answers them, by name. */
export function agentsOf(value: JsonValue | undefined): AgentInfo[] {
	return asArray(asObject(value).items).map(agentInfoOf);
}

/** Whether the caller may make agents and set their bound fields (62.14). */
export function agentsCapsOf(value: JsonValue | undefined): {
	readonly canMake: boolean;
	readonly canAdmin: boolean;
} {
	const one = asObject(value);
	return {
		canMake: asFlag(one.can_make),
		canAdmin: asFlag(one.can_admin),
	};
}

/** The pull open on each task, from `orch_merge_list`'s three open lists (a merged or done one
 * is not open, so it is not there). */
export function openPullsOf(merge: MergeList): Record<string, OpenPull> {
	const pulls: Record<string, OpenPull> = {};
	for (const row of [...merge.ready, ...merge.coming, ...merge.held]) {
		if (row.task === "") {
			continue;
		}
		pulls[`${row.project}/${row.task}`] = { number: row.number, url: row.url };
	}
	return pulls;
}

/** A project's tasks, as `orch_list_tasks` answers them. */
export function tasksOf(value: JsonValue | undefined): Task[] {
	return asArray(asObject(value).tasks).map(taskOf);
}

/** The harnesses, as `orch_list_runners` answers them (25.11): what an agent's editor offers. */
export function runnersOf(value: JsonValue | undefined): Runner[] {
	return asArray(asObject(value).items).map((item) => {
		const one = asObject(item);
		const health = asObject(one.health);
		const signIns = asArray(one.sign_ins).map((signIn) => asObject(signIn));
		return {
			host: asText(one.host),
			runner: asText(one.runner),
			installed: asFlag(health.installed),
			signed_in:
				signIns.length === 0
					? asFlag(health.signed_in)
					: signIns.some((signIn) => asFlag(signIn.signed_in)),
			version: asText(health.version),
			models: asArray(one.models).map((model) => {
				const each = asObject(model);
				return { id: asText(each.id), name: asText(each.name) };
			}),
			sign_ins: signIns
				.map((signIn) => ({
					name: asText(signIn.name),
					signed_in: asFlag(signIn.signed_in),
				}))
				.filter((one) => one.name !== ""),
			problems: asArray(health.problems).map((problem) => asText(problem)),
		};
	});
}

/** One harness on one host, as the Machines view draws it (29.9): what it is, whether it is signed
 * in, what is wrong with it, and the version it is behind. */
export interface HarnessState {
	readonly runner: string;
	readonly installed: boolean;
	readonly version: string | null;
	/** The newest version there is, when udl could tell it is a newer one (else null). */
	readonly update: string | null;
	readonly signed_in: boolean;
	readonly account: string | null;
	readonly plan: string | null;
	readonly guards: boolean;
	/** When its quota is back, if it is out of one (27.7). */
	readonly limited_until: string | null;
	/** What the harness's own doctor says is wrong. */
	readonly problems: readonly string[];
	/** Anything else worth showing (a missing sign-in's hint). */
	readonly detail: string | null;
	/** The harness's sign-ins on this host (62.12). */
	readonly sign_ins: readonly SignInState[];
}

/** A host and the harnesses it runs: the Machines view's card (29.9). */
export interface Machine {
	readonly host: string;
	readonly harnesses: HarnessState[];
}

/** The harnesses, host by host, as `orch_list_runners` answers them (29.9's Machines view). */
export function machinesOf(value: JsonValue | undefined): Machine[] {
	const machines: Machine[] = [];
	for (const item of asArray(asObject(value).items)) {
		const one = asObject(item);
		const health = asObject(one.health);
		const host = asText(one.host);
		const version = asText(health.version) === "" ? null : asText(health.version);
		const latest = asText(health.latest);
		const harness: HarnessState = {
			runner: asText(one.runner),
			installed: asFlag(health.installed),
			version,
			// (A version udl cannot compare is not an update: it says nothing rather than guess.)
			update: latest !== "" && version !== null && latest !== version ? latest : null,
			signed_in: asFlag(health.signed_in),
			account: asText(health.account) === "" ? null : asText(health.account),
			plan: asText(health.plan) === "" ? null : asText(health.plan),
			guards: asFlag(health.guards),
			limited_until: asText(health.limited_until) === "" ? null : asText(health.limited_until),
			problems: asArray(health.problems).map((problem) => asText(problem)),
			detail: asText(health.detail) === "" ? null : asText(health.detail),
			sign_ins: asArray(one.sign_ins).map((raw) => {
				const each = asObject(raw);
				return {
					name: asText(each.name),
					folder: asText(each.folder),
					default: asFlag(each.default),
					signed_in: asFlag(each.signed_in),
					account: asText(each.account) === "" ? null : asText(each.account),
					plan: asText(each.plan) === "" ? null : asText(each.plan),
					problems: asArray(each.problems).map((problem) => asText(problem)),
					agents: asArray(each.agents).map((agent) => asText(agent)),
				};
			}),
		};
		const found = machines.find((machine) => machine.host === host);
		if (found === undefined) {
			machines.push({ host, harnesses: [harness] });
		} else {
			found.harnesses.push(harness);
		}
	}
	return machines;
}

/** The (host, runner) pairs udl could not ask, and why (`orch_list_runners`'s own `problems`). */
export function runnerProblemsOf(value: JsonValue | undefined): string[] {
	return asArray(asObject(value).problems).map((problem) => asText(problem));
}

/** A sign-in 25.11 is relaying, as `orch_runner_login` (an attempt) and `orch_runner_login_status`
 * (`{attempt}`) answer it. */
export interface SignInReport {
	readonly id: string;
	readonly host: string;
	readonly runner: string;
	/** What the harness printed: the text, and the link to open. */
	readonly prompt: string;
	/** What it wants back: nothing, or a code. */
	readonly expects: "none" | "code";
	/** The command to run on the host, when it cannot be driven without a terminal. */
	readonly command: string | null;
	readonly done: boolean;
	readonly ok: boolean | null;
}

/** A sign-in attempt, from either answer (`orch_runner_login`'s, or a status's `{attempt}`). */
export function reportOfSignIn(value: JsonValue | undefined): SignInReport | null {
	const answer = asObject(value);
	const attempt = asObject(answer.attempt);
	const one = Object.keys(attempt).length === 0 ? answer : attempt;
	const id = asText(one.id);
	if (id === "") {
		return null;
	}
	const expects = asText(one.expects);
	return {
		id,
		host: asText(one.host),
		runner: asText(one.runner),
		prompt: asText(one.prompt),
		expects: expects === "code" ? "code" : "none",
		command: asText(one.command) === "" ? null : asText(one.command),
		done: asFlag(one.done),
		ok: one.ok === true ? true : one.ok === false ? false : null,
	};
}

/** A line of a plan file the importer could not place (26.7). */
export interface UnplacedLine {
	readonly source: string;
	readonly line: number;
	readonly text: string;
	readonly why: string;
}

/** What an import did, or would do: `orch_import_plan`'s report (26.7), drawn by 29.9's view. */
export interface ImportReport {
	readonly created: readonly string[];
	readonly updated: readonly string[];
	readonly unchanged: readonly string[];
	/** The tasks udl has moved on from what the plan says, kept as udl has them. */
	readonly kept: readonly string[];
	readonly unplaced: readonly UnplacedLine[];
}

/** `orch_import_plan`'s report, as its own result view draws it (29.9). */
export function reportOf(value: JsonValue | undefined): ImportReport {
	const one = asObject(value);
	return {
		created: asArray(one.created).map((key) => asText(key)),
		updated: asArray(one.updated).map((key) => asText(key)),
		unchanged: asArray(one.unchanged).map((key) => asText(key)),
		kept: asArray(one.kept).map((key) => asText(key)),
		unplaced: asArray(one.unplaced).map((row) => {
			const each = asObject(row);
			return {
				source: asText(each.source),
				line: asNumber(each.line),
				text: asText(each.text),
				why: asText(each.why),
			};
		}),
	};
}

/** Who an agent reports up through, nearest first, ending at the humans (empty: it is a root). */
export function chainOf(agents: readonly AgentInfo[], name: string): string[] {
	const found = agents.find((one) => one.agent.name === name);
	if (found === undefined) {
		return [];
	}
	const chain: string[] = [];
	let above = found.agent.manager;
	// (A stored tree has no cycles — udl refuses to make one — but a page is not a place to
	// loop forever if one is ever read: a name already walked ends the chain.)
	while (above !== null && !chain.includes(above) && chain.length < agents.length) {
		chain.push(above);
		above = agents.find((one) => one.agent.name === above)?.agent.manager ?? null;
	}
	return chain;
}

/** Whether `above` is somewhere up `name`'s chain: the check a drag makes before it asks. */
export function isAbove(agents: readonly AgentInfo[], above: string, name: string): boolean {
	return chainOf(agents, name).includes(above);
}

/** A session, as `orch_get_session` answers it. */
export function sessionOf(value: JsonValue | undefined): Session {
	const one = asObject(value);
	const ref = asObject(one.ref);
	return {
		id: asText(one.id),
		agent: asText(one.agent),
		task: asText(one.task),
		state: asText(one.state),
		turns: asNumber(one.turns),
		tokens_in: asNumber(one.tokens_in),
		tokens_out: asNumber(one.tokens_out),
		cost: asDecimal(one.cost),
		last_text: asText(one.last_text),
		created_at: asText(one.created_at),
		limited_until: typeof one.limited_until === "string" ? one.limited_until : null,
		sign_in: asText(one.sign_in) === "" ? "Default" : asText(one.sign_in),
		ref: {
			runner: asText(ref.runner),
			id: asText(ref.id),
			cwd: asText(ref.cwd),
			host: asText(ref.host),
		},
		total: asNumber(one.total),
		events: asArray(one.events).map(spokenOf),
	};
}

/** What the board reads, from the four answers it made. */
export function boardOf(
	features: JsonValue | undefined,
	tasks: JsonValue | undefined,
	agents: JsonValue | undefined,
	suggestions: JsonValue | undefined,
	merge?: JsonValue | undefined,
	progress?: JsonValue | undefined,
): Board {
	return {
		project: asText(asObject(features).project),
		features: asArray(asObject(features).features).map(featureOf),
		tasks: asArray(asObject(tasks).tasks).map(taskOf),
		agents: asArray(asObject(agents).items).map(agentOf),
		suggestions: asArray(asObject(suggestions).suggestions).map(suggestionOf),
		merge: mergeListOf(merge),
		progress: progressOf(progress),
	};
}

/** A note, as a feature's or a task's answer sends it. */
function noteOf(value: JsonValue): Note {
	const one = asObject(value);
	return {
		id: typeof one.id === "string" ? one.id : null,
		at: asText(one.at),
		author: asText(one.author),
		note_kind: asText(one.note_kind),
		text: asText(one.text),
		reply_to: typeof one.reply_to === "string" ? one.reply_to : null,
		mentions: asArray(one.mentions).map((raw) => {
			const mention = asObject(raw);
			return {
				kind: asText(mention.kind, "model"),
				runner: typeof mention.runner === "string" ? mention.runner : null,
				provider: typeof mention.provider === "string" ? mention.provider : null,
				host: typeof mention.host === "string" ? mention.host : null,
				model: asText(mention.model),
			};
		}),
		asked_by: asText(one.asked_by),
		runs: asArray(one.runs).map(mentionRunOf),
	};
}

/** What is known of a pull, from a link's own `state`. */
function pullStateOf(state: JsonValue): PullState {
	const one = asObject(state);
	return {
		...(typeof one.checks === "string" ? { checks: one.checks } : {}),
		...(typeof one.review === "string" ? { review: one.review } : {}),
		...(typeof one.unverified === "string" ? { unverified: one.unverified } : {}),
	};
}

/** A link, as a feature's or a task's answer sends it. */
function linkOf(value: JsonValue): Link {
	const one = asObject(value);
	const state = asObject(one.state);
	return {
		link_kind: asText(one.link_kind),
		url: asText(one.url),
		title: asText(one.title),
		state: pullStateOf(state),
	};
}

/** What a feature's tasks come to, as `orch_get_feature` sends it. */
function totalsOf(value: JsonValue | undefined): Totals {
	const totals = asObject(value);
	return {
		points: asNumber(totals.points),
		points_merged: asNumber(totals.points_merged),
		points_ready: asNumber(totals.points_ready),
		tasks: asCount(totals.tasks),
		tasks_merged: asNumber(totals.tasks_merged),
		unsized: asNumber(totals.unsized),
	};
}

/** A feature, with what hangs on it (29.5's page). */
export function featureInfoOf(value: JsonValue | undefined): FeatureInfo {
	const info = asObject(value);
	const feature = asObject(info.feature);
	return {
		feature: featureOf(feature),
		spec: asText(feature.spec),
		status: asText(feature.status),
		totals: totalsOf(info.totals),
		tasks: asArray(info.tasks).map(taskOf),
		links: asArray(info.links).map(linkOf),
		notes: asArray(info.notes).map(noteOf),
	};
}

/** A task, with what hangs on it (29.5's page). `unblocks` is the keys of the tasks whose
 * `needs` name it: udl answers that from the feature's tasks, which the page reads too. */
export function taskInfoOf(value: JsonValue | undefined, unblocks: readonly string[]): TaskInfo {
	const info = asObject(value ?? {});
	const feature =
		info.feature === null || info.feature === undefined ? null : asObject(info.feature);
	return {
		task: taskOf(info.task),
		feature: feature === null ? null : featureOf(feature),
		links: asArray(info.links).map(linkOf),
		notes: asArray(info.notes).map(noteOf),
		questions: asArray(info.questions).map(questionOf),
		unblocks,
		last_push: lastPushOf(info.last_push),
	};
}

function pushGuardOf(value: JsonValue): PushGuard {
	const one = asObject(value);
	return {
		name: asText(one.name),
		title: asText(one.title),
		state: asText(one.state),
		required: one.required !== false,
		exit_code: typeof one.exit_code === "number" ? one.exit_code : null,
		seconds: typeof one.seconds === "number" ? one.seconds : null,
		why: asText(one.why),
		used_again: one.used_again === true,
		output: asText(one.output),
	};
}

function lastPushOf(value: JsonValue | undefined): LastPush | null {
	if (value === null || value === undefined) {
		return null;
	}
	const one = asObject(value);
	return {
		job: asText(one.job),
		state: asText(one.state),
		guard_files: asArray(one.guard_files).map((part) => asText(part)),
		guards: asArray(one.guards).map(pushGuardOf),
	};
}

/** What a task is expected to take, as `orch_estimate` sends it. */
export function estimateOf(value: JsonValue | undefined): Estimate {
	const one = asObject(value);
	return {
		size: asSize(one.size),
		estimate: typeof one.estimate === "string" ? one.estimate : null,
		worked: asText(one.worked),
	};
}

/** Whether what a task waits on is a question's key (`Q-<n>`), rather than a line of text. */
export function isQuestionKey(value: string): boolean {
	return /^Q-\d+$/.test(value);
}

/**
 * An ISO 8601 duration (`PT4H`, `PT1H20M`, `P1DT2H`) as a person reads it (`4h`, `1h 20m`,
 * `1d 2h`): what `orch_estimate` sends for what a task takes and has taken. Anything that is not
 * one is handed back as it came, so a caller may show it as it is.
 */
export function durationOf(value: string): string {
	const match = /^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?)?$/.exec(value);
	if (match === null) {
		return value;
	}
	const [, days, hours, minutes, seconds] = match;
	const parts: string[] = [];
	if (days !== undefined) {
		parts.push(`${days}d`);
	}
	if (hours !== undefined) {
		parts.push(`${hours}h`);
	}
	if (minutes !== undefined) {
		parts.push(`${minutes}m`);
	}
	if (seconds !== undefined) {
		parts.push(`${seconds}s`);
	}
	return parts.length === 0 ? "0m" : parts.join(" ");
}

/** Whether a pull may be merged, as `orch_readiness` sends it. */
export function readinessOf(value: JsonValue | undefined): Readiness {
	const one = asObject(value);
	return {
		ready: asFlag(one.ready),
		held: asFlag(one.held),
		blockers: asArray(one.blockers).map((blocker) => asText(blocker)),
		pending: asArray(one.pending).map((kind) => asText(kind)),
		open_items: asArray(one.open_items).map((value) => {
			const item = asObject(value);
			return {
				number: asText(item.number),
				status: asText(item.status),
				text: asText(item.text),
			};
		}),
		waited: asNumber(one.waited),
	};
}

/** The session a task is in, from `orch_list_agents`: the agent whose session is that task. */
/** `said`, as the transcript holds it (`turn` and `at` come from the record around it). */
function spokenFrom(said: JsonObject, turn: number, at: string): Spoken {
	return {
		turn,
		at,
		kind: asText(said.kind),
		text: asText(said.text),
		name: asText(said.name),
		summary: asText(said.summary),
		ok: typeof said.ok === "boolean" ? said.ok : null,
		cost: asDecimal(said.cost),
		tokens_in: asNumber(said.input_tokens),
		tokens_out: asNumber(said.output_tokens),
		reason: asText(said.reason),
		message: asText(said.message),
		until: typeof said.until === "string" ? said.until : null,
	};
}

/** A permission a chat's harness asked for, as the chat's answer carries it. */
function permissionOf(value: JsonValue | undefined): ChatPermission | null {
	if (value === undefined || value === null) {
		return null;
	}
	const one = asObject(value);
	return {
		id: asText(one.id),
		tool: asText(one.tool),
		input: asObject(one.input),
		state: asText(one.state, "pending"),
		message: asText(one.message),
		allowed_for_chat: asFlag(one.allowed_for_chat),
		asked_at: asText(one.asked_at),
	};
}

/** A chat, as `orch_chat_get` (or `orch_chat_start`) answers it. */
function chatAboutOf(value: JsonValue | undefined): ChatAbout | null {
	if (value === undefined || value === null) return null;
	const one = asObject(value);
	return {
		item: asText(one.item),
		note: typeof one.note === "string" && one.note !== "" ? one.note : null,
		quote: asText(one.quote),
	};
}

export function chatOf(value: JsonValue | undefined): Chat {
	const one = asObject(value);
	return {
		id: asText(one.id),
		owner: asText(one.owner),
		runner: asText(one.runner),
		provider: asText(one.provider),
		about: chatAboutOf(one.about),
		model: asText(one.model),
		permission_mode: asText(one.permission_mode, "manual"),
		host: asText(one.host, "local"),
		sign_in: asText(one.sign_in) === "" ? "Default" : asText(one.sign_in),
		directory: asText(one.directory),
		state: asText(one.state),
		title: asText(one.title),
		turns: asNumber(one.turns),
		tokens_in: asNumber(one.tokens_in),
		tokens_out: asNumber(one.tokens_out),
		cost: asDecimal(one.cost),
		last_error: asText(one.last_error),
		last_text: asText(one.last_text),
		pending: asNumber(one.pending),
		created_at: asText(one.created_at),
		updated_at: asText(one.updated_at),
		permission: permissionOf(one.permission),
		// (A chat's events are the events themselves: a session's are records of them.)
		events: asArray(one.events).map((event) => spokenFrom(asObject(event), 0, "")),
		total: asNumber(one.total),
	};
}

/** A person's chats, as `orch_chat_list` answers them (the most recently spoken in first). */
export function chatsOf(value: JsonValue | undefined): Chat[] {
	return asArray(asObject(value).items).map(chatOf);
}

/** Whether `chat` is in a turn now (its composer offers End chat, and its answer is coming). */
export function isChatting(chat: Chat | null): boolean {
	return chat !== null && (chat.state === "running" || chat.state === "starting");
}

/** Whether `chat` takes no more turns (it ended, or its harness failed). */
export function isOver(chat: Chat | null): boolean {
	return chat !== null && (chat.state === "ended" || chat.state === "failed");
}

export function sessionOfTask(agents: JsonValue | undefined, key: string): TaskSession | null {
	for (const item of asArray(asObject(agents).items)) {
		const info = asObject(item);
		if (info.session === null || info.session === undefined) {
			continue;
		}
		const session = asObject(info.session);
		if (asText(session.task) !== key) {
			continue;
		}
		return {
			agent: asText(asObject(info.agent).name),
			id: asText(session.id),
			state: asText(session.state),
		};
	}
	return null;
}
