/**
 * What the plugin reads of udl's answers: the orchestrator's own shapes, as the operations send
 * them, as schemas (45.48). Only what the plugin draws is here, and reading is lenient (`read.ts`):
 * a page never reads a field blind, and never fails on one.
 */

import type { JsonValue } from "@udl/ui-sdk";
import {
	count,
	decimal,
	filled,
	flag,
	jsonObject,
	list,
	type MayOmit,
	made,
	number,
	objectOrNull,
	oneOf,
	onUnlessOff,
	onUnlessSent,
	orNull,
	type Read,
	record,
	shape,
	text,
	textIfSent,
	textOr,
	textOrNull,
	wordOr,
	yesNoOrNull,
} from "./read";

/** A task's size (26.8). */
const Size = oneOf(["S", "M", "L", "XL"]);
export type Size = NonNullable<Read<typeof Size>>;

/** What is known of a pull (`Link.state`): its checks and the review bot's word. */
const PullState = shape({
	checks: textIfSent,
	review: textIfSent,
	unverified: textIfSent,
});
export type PullState = Read<typeof PullState>;

/** A review thread of a pull (45.61): what somebody said on a line of its diff. */
const PullThread = shape({
	id: text,
	path: text,
	/** The line it is on (null: the whole file). */
	line: count,
	closed: flag,
	/** Whether its lines changed since it was opened. */
	outdated: flag,
	author: text,
	text,
	/** Who answered last (empty: nobody, and then it is closed only with a reply). */
	answered_by: text,
	answer: text,
	url: text,
});
export type PullThread = Read<typeof PullThread>;

/** One task in a merge list (28.3). */
const MergeRow = shape({
	/** The project its task is in (the list it came from: a key is only unique within one). */
	project: text,
	task: text,
	feature: text,
	title: text,
	number,
	/** The GitHub repository it is in (`owner/name`): what a merge is confirmed by. */
	repo: text,
	url: text,
	sha: text,
	/** How its pull's checks are: pass, fail, pending or none. */
	checks: text,
	/** What its pull's review says: approve, changes, commented or none. */
	review: text,
	/** Who merged it (a done row's; empty for one not merged). */
	merged_by: text,
	state: text,
	blockers: list(text),
	/** Its pull's review threads that are open. */
	threads: list(PullThread),
	/** The tasks that needed it (what followed a merge: they rebase and push again). */
	followed: list(text),
	merger: textOrNull,
	/** Guard files this task's push changed (it changes its own checks). */
	guard_files: list(text),
});
export type MergeRow = Read<typeof MergeRow>;

/** A project's merge list: ready, coming, held, and what merged lately. Each row says the
 * list's project, because a key is only unique within one. */
const MergeList = made(
	shape({
		project: text,
		auto_merge: flag,
		merger: textOrNull,
		ready: list(MergeRow),
		coming: list(MergeRow),
		held: list(MergeRow),
		done: list(MergeRow),
	}),
	(merge) => {
		const here = (rows: readonly MergeRow[]) =>
			rows.map((row) => ({ ...row, project: merge.project }));
		return {
			...merge,
			ready: here(merge.ready),
			coming: here(merge.coming),
			held: here(merge.held),
			done: here(merge.done),
		};
	},
);
export type MergeList = Read<typeof MergeList>;

/** A question an agent asked (28.1). */
const Question = shape({
	key: text,
	project: text,
	title: text,
	text,
	asked_by: text,
	/** Who it is asked of, and whether that is the one who reads it (45.55). */
	to: text,
	for_me: flag,
	/** Whoever it was asked of is gone: it is everybody's again. */
	returned: flag,
	state: text,
	task: textOrNull,
	options: list(text),
	blocking: flag,
	/** What was answered, by whom, and what was done instead when it was closed unanswered. */
	answer: textOrNull,
	answered_by: textOrNull,
	outcome: textOrNull,
	escalated: flag,
});
export type Question = Read<typeof Question>;

/** One thing said on a question's thread (28.1). */
const Message = shape({
	text,
	author: text,
	at: text,
});
export type Message = Read<typeof Message>;

const SentMention = shape({
	kind: textOr("model"),
	runner: textOrNull,
	provider: textOrNull,
	host: textOrNull,
	model: text,
});

/** A note on a feature or a task (26.5), as an operation sends it. */
const Mention = made(
	SentMention,
	(one): MayOmit<Read<typeof SentMention>, "runner" | "provider" | "host"> => one,
);
export type Mention = Read<typeof Mention>;

/** One model asked by a note, and where its answer is (66.2). */
const MentionRun = shape({
	id: text,
	note: text,
	project: text,
	owner_kind: text,
	owner_key: text,
	model: Mention,
	name: text,
	state: text,
	asked_by: text,
	started_at: text,
	answered_at: textOrNull,
	ended_at: textOrNull,
	error: text,
	answer_note: textOrNull,
	tokens_in: count,
	tokens_out: count,
	cost_usd: textOrNull,
});
export type MentionRun = Read<typeof MentionRun>;

const SentNote = shape({
	id: textOrNull,
	at: text,
	author: text,
	note_kind: text,
	text,
	reply_to: textOrNull,
	mentions: list(Mention),
	asked_by: text,
	runs: list(MentionRun),
});

const Note = made(
	SentNote,
	(one): MayOmit<Read<typeof SentNote>, "id" | "reply_to" | "mentions" | "asked_by" | "runs"> =>
		one,
);
export type Note = Read<typeof Note>;

/** A question with its thread and what it names (`orch_get_question`, 28.1). */
const QuestionThread = shape({
	question: Question,
	thread: list(Message),
	tasks: list(text),
	features: list(text),
	notes: list(Note),
});
export type QuestionThread = Read<typeof QuestionThread>;

/** What only a person can do (28.2). */
const Action = shape({
	key: text,
	title: text,
	text,
	when: text,
	after: textOrNull,
	task: textOrNull,
	agent: textOrNull,
	/** Who it is for (empty: anyone), and whether that is the one who reads it (45.55). */
	assignee: text,
	for_me: flag,
	/** Whoever it was for is gone: it is everybody's again. */
	returned: flag,
	notes: list(Note),
});
export type Action = Read<typeof Action>;

/** One model an agent cannot use now (44.1): what is out, and when it may be back. */
const ModelOutage = shape({
	model: text,
	until: text,
	why: text,
	since: text,
});
export type ModelOutage = Read<typeof ModelOutage>;

/** What an agent is doing, in a line (28.4's inbox strip). */
const AgentLine = shape({
	name: text,
	title: text,
	role: text,
	state: text,
	task: textOrNull,
	line: text,
	/** The model it is on now (44.2). */
	current_model: text,
	/** The model it switched from, when its session is on another model (44.2). */
	switched_from: text,
	/** The models that are out for it now, earliest back first (44.2). */
	outages: list(ModelOutage),
	/** When every model it may use is out, the earliest time one is back (44.2); null when at
	 * least one is usable. */
	models_out_until: filled,
});
export type AgentLine = Read<typeof AgentLine>;

/** An answer waiting in the inbox (66.2). */
const MentionAnswer = shape({
	run: text,
	note: text,
	answer_note: textOrNull,
	project: text,
	owner_kind: text,
	owner_key: text,
	name: text,
	at: text,
});
export type MentionAnswer = Read<typeof MentionAnswer>;

/** The inbox: what waits on a person, in one answer (28.4). */
const Inbox = shape({
	project: text,
	who: wordOr(["me", "all"], "me"),
	merge: MergeList,
	questions: list(Question),
	actions: list(Action),
	agents: list(AgentLine),
	answers: list(MentionAnswer),
	updated_at: text,
});
export type Inbox = Read<typeof Inbox>;

const featureFields = {
	key: text,
	project: text,
	title: text,
	status: text,
};

/** A feature: a part of a project's work (26.2). */
const Feature = shape(featureFields);
export type Feature = Read<typeof Feature>;

/** A task: one piece of a feature (26.3, 26.8). */
const Task = shape({
	key: text,
	/** The project it is in (a task's key is only unique within one). */
	project: text,
	feature: text,
	title: text,
	state: text,
	assignee: textOrNull,
	size: Size,
	tags: list(text),
	needs: list(text),
	spec: text,
	/** Why it is held (built now, merged later), or null. */
	hold: filled,
	blocked_on: textOrNull,
	repo: text,
	branch: text,
	worktree: text,
	task_kind: text,
});
export type Task = Read<typeof Task>;

const SentMentionable = shape({
	name: text,
	kind: textOr("model"),
	runner: filled,
	provider: filled,
	host: filled,
	model: text,
	costs_money: yesNoOrNull,
});

/** A model that can be mentioned in a comment, as `orch_list_mentionable` names it. */
const Mentionable = made(
	SentMentionable,
	(one): MayOmit<Read<typeof SentMentionable>, "runner" | "provider" | "host"> => one,
);
export type Mentionable = Read<typeof Mentionable>;

/** A typed pointer from a feature or a task to something else (26.4). */
const Link = shape({
	link_kind: text,
	url: text,
	title: text,
	state: PullState,
});
export type Link = Read<typeof Link>;

/** What a feature's or a project's tasks come to, in points (26.8) and in tasks (45.19). */
const Totals = shape({
	points: number,
	points_merged: number,
	points_ready: number,
	/** How many tasks it has, or null when an older udl sent no task counts. */
	tasks: count,
	tasks_merged: number,
	/** How many of its tasks have no size yet. */
	unsized: number,
});
export type Totals = Read<typeof Totals>;

/** A feature, with what hangs on it: its spec, its tasks, its links, its notes, its totals. */
const FeatureInfo = made(
	shape({
		feature: shape({ ...featureFields, spec: text }),
		totals: Totals,
		tasks: list(Task),
		links: list(Link),
		notes: list(Note),
	}),
	({ feature: { spec, ...feature }, ...info }) => ({
		...info,
		feature,
		spec,
		status: feature.status,
	}),
);
export type FeatureInfo = Read<typeof FeatureInfo>;

/** One guard of a task's last push (62.4). */
const PushGuard = shape({
	name: text,
	title: text,
	state: text,
	required: onUnlessOff,
	exit_code: count,
	seconds: count,
	why: text,
	used_again: flag,
	output: text,
});
export type PushGuard = Read<typeof PushGuard>;

/** A task's newest push job and its guards (62.4). */
const LastPush = shape({
	job: text,
	state: text,
	guard_files: list(text),
	guards: list(PushGuard),
});
export type LastPush = Read<typeof LastPush>;

/** A task, with what hangs on it: its feature, its links, its notes, its questions, and the
 * tasks that wait on it. */
const TaskInfo = shape({
	task: Task,
	feature: orNull(Feature),
	links: list(Link),
	notes: list(Note),
	questions: list(Question),
	unblocks: list(text),
	last_push: orNull(LastPush),
});
export type TaskInfo = Read<typeof TaskInfo>;

/** What a task is expected to take, and what it has taken (27.10). */
const Estimate = shape({
	size: Size,
	estimate: textOrNull,
	worked: text,
});
export type Estimate = Read<typeof Estimate>;

/** One of the review bot's items, as udl reads it out of the bot's comment (27.6). */
const ReviewItem = shape({
	/** Its number in the comment (`1`, or empty for a row without one). */
	number: text,
	/** Where it is; anything but `fixed` keeps the pull from being ready. */
	status: text,
	text,
});
export type ReviewItem = Read<typeof ReviewItem>;

/** Whether a task's pull may be merged, and what it waits on (27.6). */
const Readiness = shape({
	ready: flag,
	held: flag,
	blockers: list(text),
	pending: list(text),
	open_items: list(ReviewItem),
	waited: number,
});
export type Readiness = Read<typeof Readiness>;

/** A task on an agent's queue, as `orch_list_agents` sends it (29.4). */
const QueueEntry = shape({
	key: text,
	/** The project its task is in (a key is only unique within one). */
	project: text,
	feature: text,
	title: text,
	state: text,
	position: count,
});
export type QueueEntry = Read<typeof QueueEntry>;

/** An agent, as the board shows it (27.1, 29.4): what it is, what it is doing, its queue, and
 * the agents that report to it. */
const Agent = made(
	shape({
		agent: shape({ name: text, title: text, role: text, model: text }),
		status: text,
		current_model: text,
		switched_from: text,
		outages: list(ModelOutage),
		queue: list(QueueEntry),
		reports: list(text),
	}),
	({ agent, ...info }) => ({ ...agent, ...info }),
);
export type Agent = Read<typeof Agent>;

/** A task suggested next, with the agent it suits and why (27.4, 29.4). */
const Suggestion = shape({
	task: text,
	title: text,
	feature: text,
	agent: text,
	score: number,
	reasons: list(text),
	/** The task whose branch it stacks on, when its need is `ready` and not merged yet. */
	stack_on: textOrNull,
});
export type Suggestion = Read<typeof Suggestion>;

/** A feature's points and tasks, as `orch_progress` sends them (27.10, 45.19): its bar, per
 * Q-8. `tasks` is null for an answer from an older udl that sent no task counts. */
const FeaturePoints = shape({
	key: text,
	points: number,
	merged: number,
	tasks: count,
	tasks_merged: number,
	unsized: number,
});
export type FeaturePoints = Read<typeof FeaturePoints>;

/** What a point costs a model, as `orch_progress` sends it (27.10): an agent's column's hours. */
const ModelRate = made(
	shape({ model: text, hours_per_point: shape({ hours: number }) }),
	({ model, hours_per_point }) => ({ model, hours_per_point: hours_per_point.hours }),
);
export type ModelRate = Read<typeof ModelRate>;

/** The board's share of a project's progress (27.10). */
const Progress = shape({
	features: list(FeaturePoints),
	models: list(ModelRate),
});
export type Progress = Read<typeof Progress>;

const sessionFields = {
	id: text,
	task: text,
	state: text,
	turns: number,
	tokens_in: number,
	tokens_out: number,
	cost: decimal,
	last_text: text,
};

/** What a session has used and where it got to, as an agent's own answer carries it (27.9). */
const SessionSummary = shape(sessionFields);
export type SessionSummary = Read<typeof SessionSummary>;

/** One of a runner's events, as it sends it (27.9's `AnAgentEvent`). */
const RunnerEvent = shape({
	/** Which of the runner's events it is (`text_delta`, `tool_started`, `usage`, …). */
	kind: text,
	/** What it said, for the kinds that say something. */
	text,
	/** The tool's name, for a tool's events. */
	name: text,
	/** What a tool is doing, in a line. */
	summary: text,
	/** Whether a tool that ended worked (null: it is not a tool's end). */
	ok: yesNoOrNull,
	/** What a turn's usage cost, when the harness said. */
	cost: decimal,
	input_tokens: number,
	output_tokens: number,
	/** How a turn ended, for `turn_ended`. */
	reason: text,
	/** What a failed or a limited runner said (`runner_failed`, `runner_limited`). */
	message: text,
	/** When a limited runner's quota is back, if it said (`runner_limited`). */
	until: textOrNull,
});

/** `event` as the transcript shows it: the turn it happened in (0: before the first one), and
 * when it was stored. */
const spoken = (
	{ input_tokens, output_tokens, ...event }: Read<typeof RunnerEvent>,
	turn: number,
	at: string,
) => ({ ...event, turn, at, tokens_in: input_tokens, tokens_out: output_tokens });

/** One thing a session's runner said, as its transcript holds it: a record around the event. */
const Spoken = made(shape({ event: RunnerEvent, turn: number, at: text }), (one) =>
	spoken(one.event, one.turn, one.at),
);
export type Spoken = Read<typeof Spoken>;

/** One thing said in a chat, whose events are the events themselves. */
const SaidInChat = made(RunnerEvent, (event) => spoken(event, 0, ""));

/** The harness's own session: the runner, its id, the folder and the host. */
const SessionRef = shape({ runner: text, id: text, cwd: text, host: text });
export type SessionRef = Read<typeof SessionRef>;

/** A session with its transcript, as `orch_get_session` answers it. */
const Session = shape({
	...sessionFields,
	agent: text,
	created_at: text,
	limited_until: textOrNull,
	ref: SessionRef,
	/** How many events its transcript has (`events` is the page). */
	total: number,
	events: list(Spoken),
});
export type Session = Read<typeof Session>;

/** A permission a chat's harness asked for, and where it got to (27.11). */
const ChatPermission = shape({
	/** Its id (what `orch_chat_permission` takes). */
	id: text,
	/** The tool it wants (`Bash`, `Edit`, …). */
	tool: text,
	/** What it wants to use it on, as the harness asked. */
	input: jsonObject,
	/** `pending`, `allowed` or `denied`. */
	state: textOr("pending"),
	/** Why it was denied, when the person said why. */
	message: text,
	/** Whether the person allowed this tool for the rest of the chat. */
	allowed_for_chat: flag,
	asked_at: text,
});
export type ChatPermission = Read<typeof ChatPermission>;

/** What a comment chat belongs to (66.3): the item, the note and a quoted line. */
const ChatAbout = shape({
	item: text,
	note: filled,
	quote: text,
});
export type ChatAbout = Read<typeof ChatAbout>;

/** A person's chat with their own harness (27.11), as `orch_chat_get` answers it. */
const Chat = shape({
	id: text,
	/** Whose it is (`user:<name>`). */
	owner: text,
	/** The harness it is in (`claude-code`). */
	runner: text,
	/** The AI provider it uses instead of a harness (empty for a harness). */
	provider: text,
	/** What the chat belongs to (null: no item). */
	about: orNull(ChatAbout),
	/** The model it was asked for (empty: the harness's own default). */
	model: text,
	permission_mode: textOr("manual"),
	host: textOr("local"),
	directory: text,
	/** `starting`, `running`, `idle`, `limited`, `failed` or `ended`. */
	state: text,
	title: text,
	turns: number,
	tokens_in: number,
	tokens_out: number,
	cost: decimal,
	last_error: text,
	last_text: text,
	/** How many things the person said are queued for the next turns. */
	pending: number,
	created_at: text,
	updated_at: text,
	/** What its harness is waiting on, if it is waiting on one. */
	permission: orNull(ChatPermission),
	/** Its transcript (a page of it, oldest first). */
	events: list(SaidInChat),
	total: number,
});
export type Chat = Read<typeof Chat>;

/** What a manager may do for its reports (O-D10): each power is off until it is given. */
const Powers = shape({
	assign: flag,
	answer: flag,
	review: flag,
	plan: flag,
	agents: flag,
});
export type Powers = Read<typeof Powers>;

/** An agent, as its own page and its editor read it (27.9). */
const AgentDetail = shape({
	name: text,
	title: text,
	runner: text,
	model: text,
	fallbacks: list(text),
	host: text,
	role: text,
	/** The agent it reports to (null: the humans). */
	manager: filled,
	manages: Powers,
	projects: list(text),
	brief: text,
	max_nudges: number,
	max_open_tasks: number,
	enabled: onUnlessSent,
	paused: flag,
	/** Who made it: `user:alice`, `agent:boss`, `chat:…` or `automation:name`. */
	made_by: text,
});
export type AgentDetail = Read<typeof AgentDetail>;

/** One task an agent holds (63.5): what it is doing or waiting for, since when, and what it waits on. */
const OpenTask = shape({
	project: text,
	key: text,
	title: text,
	/** `working`, `waiting`, `set_aside` or `idle`. */
	state: text,
	waits_for: oneOf(["tests", "ci", "bot", "manager", "answer", "limit"]),
	since: textOrNull,
	job: textOrNull,
	pull: textOrNull,
	stacked_on: textOrNull,
});
export type OpenTask = Read<typeof OpenTask>;

/** An agent, with what its page draws: its status, its session, its queue and its reports. */
const AgentInfo = shape({
	agent: AgentDetail,
	status: text,
	session: orNull(SessionSummary),
	queue: list(QueueEntry),
	/** Its open tasks, in udl's order (63.5). */
	open: list(OpenTask),
	/** How many open tasks it may hold at once (`max_open_tasks`). */
	limit: number,
	reports: list(text),
	/** What it has left, in one line (27.14); empty for an agent with nothing to measure. */
	usage: text,
	/** The model it is on now: its session's, or its first choice when it has none (44.2). */
	current_model: text,
	/** The model it switched from, when its session is on another model (44.2). */
	switched_from: text,
	/** The models that are out for it now, earliest back first (44.2). */
	outages: list(ModelOutage),
	/** Whether the caller may use this agent as `like` (62.14). */
	can_like: flag,
	/** Whether the caller may pause, edit, delete or issue a token for it. */
	can_control: flag,
});
export type AgentInfo = Read<typeof AgentInfo>;

/** What a provider key has left, as its provider says (27.14's `KeyUsage`): never the key. */
const KeyUsage = shape({
	spent: decimal,
	limit: decimal,
	left: decimal,
	spent_today: decimal,
	free_tier: yesNoOrNull,
});
export type KeyUsage = Read<typeof KeyUsage>;

/** A free model's allowance today (27.14's `FreeUsage`): the account's, shared by its agents. */
const FreeUsage = shape({
	requests_today: number,
	allowance: number,
	left: number,
	resets_at: text,
});
export type FreeUsage = Read<typeof FreeUsage>;

/** What one agent has left (27.14's `AgentUsage`): its key's money, or its free allowance. */
const AgentUsage = shape({
	agent: text,
	runner: text,
	model: text,
	paid: objectOrNull(KeyUsage),
	free: objectOrNull(FreeUsage),
	requests_today: number,
	tokens_in: number,
	tokens_out: number,
	cost: decimal,
	limited_until: textOrNull,
	/** Where it is: `ok`, `low` (under a tenth left) or `out`. */
	state: text,
	/** Why its provider could not be read, with where to set its key (null: it could be). */
	problem: filled,
});
export type AgentUsage = Read<typeof AgentUsage>;

/** A model a harness can run on a host, as `orch_list_runners` sends it (25.11). */
const RunnerModel = shape({
	id: text,
	name: text,
});
export type RunnerModel = Read<typeof RunnerModel>;

/** A harness on a host: whether it is there, signed in, and what it can run. */
const Runner = made(
	shape({
		host: text,
		runner: text,
		health: shape({ installed: flag, signed_in: flag, version: text }),
		models: list(RunnerModel),
	}),
	({ health, ...runner }) => ({ ...runner, ...health }),
);
export type Runner = Read<typeof Runner>;

/** One thing a chat can be started with, as `orch_list_chat_models` names it (45.66). */
const ChatChoice = shape({
	name: text,
	/** Empty: the program's own choice. */
	model: text,
	/** The connections that have it; a program has none. */
	providers: list(text),
	/** Null when udl can't tell. */
	costs_money: yesNoOrNull,
});
export type ChatChoice = Read<typeof ChatChoice>;

/** A program on a machine, or an AI service, with what it can answer with (45.66). */
const ChatModelGroup = shape({
	kind: wordOr(["subscription", "service", "program"], "program"),
	title: text,
	runner: text,
	host: text,
	plan: text,
	ready: flag,
	sign_in: flag,
	problem: text,
	choices: list(ChatChoice),
});
export type ChatModelGroup = Read<typeof ChatModelGroup>;

/** What a chat can be started with, and the machines and services that did not say. */
const ChatModelList = shape({ groups: list(ChatModelGroup), problems: list(text) });
export type ChatModelList = Read<typeof ChatModelList>;

/** A task a search found (29.15), as `orch_search` sends it. */
const Found = shape({
	key: text,
	title: text,
	feature: text,
	state: text,
	tags: list(text),
});
export type Found = Read<typeof Found>;

/** One day of the burn-up, as `orch_progress` sends it (27.10). */
const SeriesPoint = shape({
	/** The day, `YYYY-MM-DD`. */
	day: text,
	/** The scope's points at its end. */
	points: number,
	/** The points merged in it. */
	merged: number,
});
export type SeriesPoint = Read<typeof SeriesPoint>;

/** When the work is done, and the spread around it (27.10). */
const Forecast = shape({
	/** When the last agent finishes, at its own rate. */
	likely: text,
	/** The earliest it could be done (the spread's 25th percentile). */
	early: text,
	/** The latest (its 75th). */
	late: text,
	/** The tasks left out of it, because nobody sized them. */
	unsized: number,
});
export type Forecast = Read<typeof Forecast>;

/** One feature's tasks, points and its own forecast (27.10, 45.19). */
const FeatureProgress = shape({
	key: text,
	title: text,
	points: number,
	merged: number,
	/** How many tasks it has (null: an older udl sent no task counts). */
	tasks: count,
	tasks_merged: number,
	unsized: number,
	/** When what is left of it is done (null: nothing sized is left, or nobody works on it). */
	forecast: objectOrNull(Forecast),
});
export type FeatureProgress = Read<typeof FeatureProgress>;

/** One model's work, as the progress page shows it (27.10). */
const ModelRow = made(
	shape({
		/** The model, as its runner was given it. */
		model: text,
		/** The runner that runs it. */
		runner: text,
		/** How many merged, sized tasks its rate is learned from. */
		tasks: number,
		/** What a point costs it, in hours, and which rate answered: its own, its project's, or an
		 * hour a point. */
		hours_per_point: shape({ hours: number, source: text }),
		/** What each size came to, in hours. */
		hours_per_size: record(number),
	}),
	({ hours_per_point: rate, ...row }) => ({
		...row,
		hours_per_point: rate.hours,
		rate_source: rate.source,
	}),
);
export type ModelRow = Read<typeof ModelRow>;

/** A merged, sized task: what it was estimated at, and what it took (27.10). */
const RecentTask = shape({
	key: text,
	title: text,
	size: text,
	/** Its size's hours, as an ISO 8601 duration (`PT4H24M`). */
	estimate: text,
	/** Its working time, as an ISO 8601 duration. */
	actual: text,
});
export type RecentTask = Read<typeof RecentTask>;

/** One sized task merged on a day, as `orch_progress`'s day list sends it (45.5). */
const DayTask = shape({
	key: text,
	title: text,
	feature: text,
	size: Size,
	points: number,
	merged_at: text,
});
export type DayTask = Read<typeof DayTask>;

/** The tasks merged on the day asked for (45.5). */
const DayProgress = shape({
	day: text,
	points: number,
	tasks: list(DayTask),
});
export type DayProgress = Read<typeof DayProgress>;

/** How many tasks a project has, in all and in each state (45.24). */
const TaskCounts = shape({
	total: number,
	by_state: record(number),
});
export type TaskCounts = Read<typeof TaskCounts>;

const SentProgressReport = shape({
	project: text,
	series: list(SeriesPoint),
	/** The whole scope: every sized task's points, merged or not. */
	points: number,
	/** The points merged, all of them (not only those the series' days hold). */
	merged: number,
	/** The points merged a day over the last seven. */
	pace: number,
	/** When the work is done (null: nothing is left, or nobody works on it). */
	forecast: objectOrNull(Forecast),
	/** How many tasks it has, in all and in each state (null: an older udl did not say). */
	tasks: objectOrNull(TaskCounts),
	features: list(FeatureProgress),
	models: list(ModelRow),
	recent: list(RecentTask),
	/** The median of actual ÷ estimated over them. */
	estimate_ratio: number,
});

/** A project's progress (27.10), as `orch_progress` sends it. */
const ProgressReport = made(
	SentProgressReport,
	(one): MayOmit<Read<typeof SentProgressReport>, "tasks"> => one,
);
export type ProgressReport = Read<typeof ProgressReport>;

/** One harness on one host, as the Machines view draws it (29.9): what it is, whether it is signed
 * in, what is wrong with it, and the version it is behind. */
const HostHarness = made(
	shape({
		host: text,
		runner: text,
		health: shape({
			installed: flag,
			version: filled,
			latest: filled,
			signed_in: flag,
			account: filled,
			plan: filled,
			guards: flag,
			/** When its quota is back, if it is out of one (27.7). */
			limited_until: filled,
			/** What the harness's own doctor says is wrong. */
			problems: list(text),
			/** Anything else worth showing (a missing sign-in's hint). */
			detail: filled,
		}),
	}),
	({ host, runner, health: { latest, ...health } }) => ({
		host,
		runner,
		...health,
		/** The newest version there is, when udl could tell it is a newer one (else null). */
		// (A version udl cannot compare is not an update: it says nothing rather than guess.)
		update: health.version !== null && latest !== health.version ? latest : null,
	}),
);
export type HarnessState = Omit<Read<typeof HostHarness>, "host">;

/** A host and the harnesses it runs: the Machines view's card (29.9). */
export interface Machine {
	readonly host: string;
	readonly harnesses: HarnessState[];
}

/** A sign-in 25.11 is relaying, as `orch_runner_login` (an attempt) and `orch_runner_login_status`
 * (`{attempt}`) answer it. */
const SignInReport = shape({
	id: text,
	host: text,
	runner: text,
	/** What the harness printed: the text, and the link to open. */
	prompt: text,
	/** What it wants back: nothing, or a code. */
	expects: wordOr(["none", "code"], "none"),
	/** The command to run on the host, when it cannot be driven without a terminal. */
	command: filled,
	done: flag,
	ok: yesNoOrNull,
});
export type SignInReport = Read<typeof SignInReport>;

/** A line of a plan file the importer could not place (26.7). */
const UnplacedLine = shape({
	source: text,
	line: number,
	text,
	why: text,
});
export type UnplacedLine = Read<typeof UnplacedLine>;

/** What an import did, or would do: `orch_import_plan`'s report (26.7), drawn by 29.9's view. */
const ImportReport = shape({
	created: list(text),
	updated: list(text),
	unchanged: list(text),
	/** The tasks udl has moved on from what the plan says, kept as udl has them. */
	kept: list(text),
	unplaced: list(UnplacedLine),
});
export type ImportReport = Read<typeof ImportReport>;

/** The pull open on a task: its number, and where it is. */
export interface OpenPull {
	readonly number: number;
	readonly url: string;
}

/** The session a task is in (27.7), as an agent's own answer names it. */
export interface TaskSession {
	readonly agent: string;
	readonly id: string;
	readonly state: string;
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

/** What a progress bar spans: its value and its maximum. */
export interface ProgressSpan {
	readonly value: number;
	readonly max: number;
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

/** The points a size is worth (26.8's own table). */
export const POINTS: Record<Size, number> = { S: 1, M: 3, L: 5, XL: 8 };

/** A size, or null when it is not one of the four. */
export function asSize(value: JsonValue | undefined): Size | null {
	return Size.parse(value);
}

/** Whether a question waits for the one who reads it, as the bell counts it (`orch_waiting`): it
 * is asked of them, of a role or group they are in, or of anyone (45.55). */
export function waitsForMe(question: Question): boolean {
	return question.state === "open" && question.for_me;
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

/** What a task that is open waits for. */
export type WaitFor = NonNullable<OpenTask["waits_for"]>;

/** A merge list, as `orch_merge_list` and `orch_inbox` send it. */
export function mergeListOf(value: JsonValue | undefined): MergeList {
	return MergeList.parse(value);
}

/** A found task, from what the operation answered. */
export function foundOf(value: JsonValue): Found {
	return Found.parse(value);
}

/** A question, as `orch_list_questions` and `orch_inbox` send it. */
export function questionOf(value: JsonValue): Question {
	return Question.parse(value);
}

/** A question with everything about it, as `orch_get_question` answers it. */
export function questionThreadOf(value: JsonValue | undefined): QuestionThread {
	return QuestionThread.parse(value);
}

/** The inbox, as `orch_inbox` answers it. */
export function inboxOf(value: JsonValue | undefined): Inbox {
	return Inbox.parse(value);
}

/** The board's share of a project's progress, as `orch_progress` sends it. */
export function progressOf(value: JsonValue | undefined): Progress {
	return Progress.parse(value);
}

/** A day's list, as `orch_progress_day` sends it (45.5). */
export function dayProgressOf(value: JsonValue | undefined): DayProgress {
	return DayProgress.parse(value);
}

/** A project's progress (27.10), as `orch_progress` sends it. */
export function progressReportOf(value: JsonValue | undefined): ProgressReport {
	return ProgressReport.parse(value);
}

/** One open task, as `orch_get_agent` and `orch_list_agents` send it (63.5). */
export function openTaskOf(value: JsonValue): OpenTask {
	return OpenTask.parse(value);
}

/** An agent, as `orch_get_agent` answers it. */
export function agentInfoOf(value: JsonValue | undefined): AgentInfo {
	return AgentInfo.parse(value);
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
	return AgentUsage.parse(value);
}

/** Every agent's usage, as `orch_usage` answers them (27.14). */
export function usagesOf(value: JsonValue | undefined): AgentUsage[] {
	return [...shape({ items: list(AgentUsage) }).parse(value).items];
}

/** Every agent, as `orch_list_agents` answers them, by name. */
export function agentsOf(value: JsonValue | undefined): AgentInfo[] {
	return [...shape({ items: list(AgentInfo) }).parse(value).items];
}

/** Whether the caller may make agents and set their bound fields (62.14). */
export function agentsCapsOf(value: JsonValue | undefined): {
	readonly canMake: boolean;
	readonly canAdmin: boolean;
} {
	const caps = shape({ can_make: flag, can_admin: flag }).parse(value);
	return { canMake: caps.can_make, canAdmin: caps.can_admin };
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
	return [...shape({ tasks: list(Task) }).parse(value).tasks];
}

/** The harnesses, as `orch_list_runners` answers them (25.11): what an agent's editor offers. */
export function runnersOf(value: JsonValue | undefined): Runner[] {
	return [...shape({ items: list(Runner) }).parse(value).items];
}

/** What a chat can be started with (45.66). */
export function chatModelsOf(value: JsonValue | undefined): ChatModelList {
	return ChatModelList.parse(value);
}

/** The harnesses, host by host, as `orch_list_runners` answers them (29.9's Machines view). */
export function machinesOf(value: JsonValue | undefined): Machine[] {
	const machines = new Map<string, HarnessState[]>();
	for (const { host, ...harness } of shape({ items: list(HostHarness) }).parse(value).items) {
		machines.set(host, [...(machines.get(host) ?? []), harness]);
	}
	return [...machines].map(([host, harnesses]) => ({ host, harnesses }));
}

/** The (host, runner) pairs udl could not ask, and why (`orch_list_runners`'s own `problems`). */
export function runnerProblemsOf(value: JsonValue | undefined): string[] {
	return [...shape({ problems: list(text) }).parse(value).problems];
}

/** A sign-in attempt, from either answer (`orch_runner_login`'s, or a status's `{attempt}`). */
export function reportOfSignIn(value: JsonValue | undefined): SignInReport | null {
	const { attempt } = shape({ attempt: jsonObject }).parse(value);
	const report = SignInReport.parse(Object.keys(attempt).length === 0 ? value : attempt);
	return report.id === "" ? null : report;
}

/** `orch_import_plan`'s report, as its own result view draws it (29.9). */
export function reportOf(value: JsonValue | undefined): ImportReport {
	return ImportReport.parse(value);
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
	return Session.parse(value);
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
		...shape({ project: text, features: list(Feature) }).parse(features),
		tasks: tasksOf(tasks),
		agents: shape({ items: list(Agent) }).parse(agents).items,
		...shape({ suggestions: list(Suggestion) }).parse(suggestions),
		merge: mergeListOf(merge),
		progress: progressOf(progress),
	};
}

/** A feature, with what hangs on it (29.5's page). */
export function featureInfoOf(value: JsonValue | undefined): FeatureInfo {
	return FeatureInfo.parse(value);
}

/** A task, with what hangs on it (29.5's page). `unblocks` is the keys of the tasks whose
 * `needs` name it: udl answers that from the feature's tasks, which the page reads too. */
export function taskInfoOf(value: JsonValue | undefined, unblocks: readonly string[]): TaskInfo {
	return { ...TaskInfo.parse(value), unblocks };
}

/** What a task is expected to take, as `orch_estimate` sends it. */
export function estimateOf(value: JsonValue | undefined): Estimate {
	return Estimate.parse(value);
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
	return Readiness.parse(value);
}

/** A chat, as `orch_chat_get` (or `orch_chat_start`) answers it. */
export function chatOf(value: JsonValue | undefined): Chat {
	return Chat.parse(value);
}

/** A person's chats, as `orch_chat_list` answers them (the most recently spoken in first). */
export function chatsOf(value: JsonValue | undefined): Chat[] {
	return [...shape({ items: list(Chat) }).parse(value).items];
}

/** Whether `chat` is in a turn now (its composer offers End chat, and its answer is coming). */
export function isChatting(chat: Chat | null): boolean {
	return chat !== null && (chat.state === "running" || chat.state === "starting");
}

/** Whether `chat` takes no more turns (it ended, or its harness failed). */
export function isOver(chat: Chat | null): boolean {
	return chat !== null && (chat.state === "ended" || chat.state === "failed");
}

/** The session a task is in, from `orch_list_agents`: the agent whose session is that task. */
export function sessionOfTask(agents: JsonValue | undefined, key: string): TaskSession | null {
	const session = orNull(shape({ id: text, task: text, state: text }));
	const running = shape({ items: list(shape({ agent: shape({ name: text }), session })) });
	const found = running.parse(agents).items.find((one) => one.session?.task === key);
	if (!found?.session) {
		return null;
	}
	return { agent: found.agent.name, id: found.session.id, state: found.session.state };
}

/** The models that can be mentioned, as `orch_list_mentionable` answers them. */
export function mentionablesOf(value: JsonValue | undefined): Mentionable[] {
	return [...shape({ models: list(Mentionable) }).parse(value).models];
}
