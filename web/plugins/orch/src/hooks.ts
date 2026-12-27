import type { UIContext } from "@udl/ui-sdk";
import { useCallback, useEffect, useRef, useState } from "react";
import { createStore } from "zustand/vanilla";
import { asArray, asObject, asText } from "./json";
import { mergeListOf, progressOf, type Session } from "./model";
import { type AgentState, type AgentsState, agentStore, agentsStore } from "./stores/agents";
import { type BoardState, boardStore, NO_PART_ARRIVED } from "./stores/board";
import {
	type ChatState,
	type ChatStore,
	chatStore,
	type Decision,
	type StartChat,
} from "./stores/chat";
import { type FeatureState, featureStore } from "./stores/feature";
import { type InboxState, inboxStore, type Loaded } from "./stores/inbox";
import { openKept, peekKept, setKeptWorkspace, warmKept } from "./stores/kept";
import {
	type ModelActivityState,
	modelActivityStore,
	NO_MODEL_ACTIVITY,
} from "./stores/modelActivity";
import { type ProgressState, progressStore } from "./stores/progress";
import {
	chooseProject,
	needsProject,
	type ProjectOption,
	putProjectInAddress,
	useProjectCount,
	useProjectList,
	useSelectedProject,
} from "./stores/project";
import { type QuestionsState, questionsStore } from "./stores/questions";
import { chatRunnersStore, type RunnersState, runnersStore } from "./stores/runners";
import { type SearchState, searchStore } from "./stores/search";
import { type SessionsState, sessionsStore } from "./stores/sessions";
import { type TaskState, taskStore } from "./stores/task";
import { workspaceFromLocation } from "./workspace";

/** The inbox before it is read: nothing yet, and nothing failed. */
const NO_INBOX: InboxState = { inbox: null, error: null, refused: false };

/** What a page that can change what it read is given: the state, and a way to read it again. */
export type Refreshable<T> = T & { refresh(): Promise<void> };

/** Whether "Reading …" should be drawn: only after `delay` ms with nothing to show. */
export function useReading(nothing: boolean, delay = 150): boolean {
	const [shown, setShown] = useState(false);
	useEffect(() => {
		if (!nothing) {
			setShown(false);
			return;
		}
		const timer = setTimeout(() => {
			setShown(true);
		}, delay);
		return () => {
			clearTimeout(timer);
		};
	}, [nothing, delay]);
	return nothing && shown;
}

/** The questions before they are read. */
const NO_QUESTIONS: QuestionsState = { project: "", questions: null, error: null };

/** The agents' page before it is read. */
const NO_AGENTS: AgentsState = {
	items: [],
	usage: [],
	loaded: false,
	error: null,
	refused: false,
	canMake: false,
	canAdmin: false,
};

/** An agent's page before it is read. */
const NO_AGENT: AgentState = {
	info: null,
	usage: null,
	agents: [],
	tasks: [],
	merge: mergeListOf(undefined),
	progress: progressOf(undefined),
	loaded: false,
	error: null,
	refused: false,
};

/** The harnesses before they are read. */
const NO_RUNNERS: RunnersState = {
	items: [],
	problems: [],
	answered: false,
	loaded: false,
	renewing: false,
	error: null,
};

/** The board before it is read. */
const NO_BOARD: BoardState = {
	project: "",
	features: [],
	tasks: [],
	agents: [],
	suggestions: [],
	merge: mergeListOf(undefined),
	progress: progressOf(undefined),
	error: null,
	partErrors: {},
	arrived: NO_PART_ARRIVED,
	refused: false,
};

/**
 * A store made for the page it is drawn in: made on mount, its state followed, and stopped on
 * unmount (so a page that goes away stops listening to the live connection).
 */
function useLoaded<T>(
	ctx: UIContext,
	make: (ctx: UIContext, start?: T) => Loaded<T>,
	initial: T,
	kept = "",
): Refreshable<T> {
	// (The state is the store's, from the first draw: a page visited before draws what it kept
	// at once, and reads anew behind it. A first draw only reads; the effect sets the workspace.)
	const [state, setState] = useState<T>(() =>
		kept === "" ? initial : peekKept(kept, initial, workspaceFromLocation() ?? "default"),
	);
	const [refresh, setRefresh] = useState<() => Promise<void>>(() => async () => {});
	useEffect(() => {
		setKeptWorkspace(workspaceFromLocation() ?? "default");
		const loaded =
			kept === "" ? make(ctx) : openKept(ctx, kept, initial, (start) => make(ctx, start));
		const { store, stop, refresh: again } = loaded;
		setRefresh(() => again);
		const unsubscribe = store.subscribe((next) => {
			setState(next);
		});
		setState(store.getState());
		return () => {
			unsubscribe();
			stop();
		};
	}, [ctx, make, initial, kept]);
	return { ...state, refresh };
}

/** A store that does nothing yet, while a page waits for its project. */
function idleLoaded<T>(initial: T): Loaded<T> {
	return {
		store: createStore<T>(() => initial),
		refresh: async () => {},
		stop: () => {},
	};
}

/** The kept key of the inbox, shared by the page and the hover that opens it first. */
export function inboxKeptKey(who: "me" | "all" | undefined, project: string): string {
	return `inbox:${who ?? ""}:${project}`;
}

/** The kept key of the board. */
export function boardKeptKey(project: string): string {
	return `board:${project}`;
}

/** The kept key of the progress page. */
export function progressKeptKey(project: string, range: string): string {
	return `progress:${project}:${range}`;
}

/** The kept key of the agents page. */
export const AGENTS_KEPT_KEY = "agents";

/** The inbox (28.4), as a page or the widget reads it: the default `who` when none is given. */
export function useInbox(
	ctx: UIContext,
	who?: "me" | "all",
	project = "",
	ready = true,
): Refreshable<InboxState> {
	const make = useCallback(
		(context: UIContext, start?: InboxState) =>
			ready ? inboxStore(context, who, project, start) : idleLoaded(NO_INBOX),
		[who, project, ready],
	);
	return useLoaded(ctx, make, NO_INBOX, ready ? inboxKeptKey(who, project) : "");
}

/** A feature's page before it is read. */
const NO_FEATURE: FeatureState = {
	info: null,
	points: { points: 0, merged: 0, tasks: null, tasks_merged: 0, unsized: 0, forecast: null },
	pace: 0,
	pulls: {},
	progressAnswered: false,
	error: null,
	code: null,
	refused: false,
};

/** A task's page before it is read. */
const NO_TASK: TaskState = {
	info: null,
	estimate: null,
	readiness: null,
	session: null,
	agents: [],
	error: null,
	code: null,
	refused: false,
};

/** A feature, with its own row of the project's progress (29.5). */
export function useFeature(
	ctx: UIContext,
	key: string,
	project = "",
	ready = true,
): Refreshable<FeatureState> {
	const make = useCallback(
		(inner: UIContext, start?: FeatureState) =>
			ready ? featureStore(inner, key, start, project) : idleLoaded(NO_FEATURE),
		[key, project, ready],
	);
	return useLoaded(
		ctx,
		make,
		NO_FEATURE,
		ready && project !== "" ? `feature:${project}/${key}` : "",
	);
}

/** A task, with what it takes, whether its pull may merge, and its session (29.5). */
export function useTask(
	ctx: UIContext,
	key: string,
	project = "",
	ready = true,
): Refreshable<TaskState> {
	const make = useCallback(
		(inner: UIContext, start?: TaskState) =>
			ready ? taskStore(inner, key, start, project) : idleLoaded(NO_TASK),
		[key, project, ready],
	);
	return useLoaded(ctx, make, NO_TASK, ready && project !== "" ? `task:${project}/${key}` : "");
}

/** A search before it is answered. */
const NO_SEARCH: SearchState = { project: "", query: "", tasks: null, error: null };

/** What a search finds (29.15): one read per query, again when a task changes. */
export function useSearch(
	ctx: UIContext,
	query: string,
	project = "",
	ready = true,
): Refreshable<SearchState> {
	const make = useCallback(
		(inner: UIContext) => (ready ? searchStore(inner, query, project) : idleLoaded(NO_SEARCH)),
		[query, project, ready],
	);
	return useLoaded(ctx, make, NO_SEARCH);
}

/** Every question, as the Q&A page reads them (29.7). */
export function useQuestions(
	ctx: UIContext,
	project = "",
	ready = true,
): Refreshable<QuestionsState> {
	const make = useCallback(
		(inner: UIContext) => (ready ? questionsStore(inner, project) : idleLoaded(NO_QUESTIONS)),
		[project, ready],
	);
	return useLoaded(ctx, make, NO_QUESTIONS);
}

/** The board's four lists (29.4). */
export function useBoard(ctx: UIContext, project = "", ready = true): Refreshable<BoardState> {
	// (A stable maker: the store is remade when the project does, not on every draw.)
	const make = useCallback(
		(one: UIContext, start?: BoardState) =>
			ready ? boardStore(one, project, start) : idleLoaded(NO_BOARD),
		[project, ready],
	);
	return useLoaded(ctx, make, NO_BOARD, ready ? boardKeptKey(project) : "");
}

/** The progress page before it is read. */
const NO_PROGRESS: ProgressState = {
	project: "",
	report: null,
	loaded: false,
	error: null,
	refused: false,
};

/** An idle progress store, before the page knows its project. */
function idleProgress(project: string): Loaded<ProgressState> {
	return {
		store: createStore<ProgressState>(() => ({ ...NO_PROGRESS, project })),
		refresh: async () => {},
		stop: () => {},
	};
}

/** A project's progress (29.11): its burn-up, forecast, features and learned hours. */
export function useProgress(
	ctx: UIContext,
	project: string,
	range: string,
	ready = true,
): Refreshable<ProgressState> {
	const make = useCallback(
		(one: UIContext, start?: ProgressState) =>
			ready ? progressStore(one, project, range, start) : idleProgress(project),
		[project, range, ready],
	);
	return useLoaded(ctx, make, NO_PROGRESS, ready ? progressKeptKey(project, range) : "");
}

/** What a page that works in a project has: the project, the visible ones, and any refusal. */
export interface PageProject {
	/** Whether this page works in a project at all. */
	readonly needed: boolean;
	/** The project its calls name, or "" while it is being worked out or when none is available. */
	readonly project: string;
	/** The projects the person may see, by name. */
	readonly projects: readonly ProjectOption[];
	/** Whether the list of projects has been answered. */
	readonly loaded: boolean;
	/** Whether there is no project at all yet (not an error, an empty state). */
	readonly none: boolean;
	/** What is wrong, in one sentence, or null. */
	readonly error: string | null;
}

const NO_PAGE_PROJECT: PageProject = {
	needed: false,
	project: "",
	projects: [],
	loaded: false,
	none: false,
	error: null,
};

/**
 * The project a page works in (45.12): its address first, else the workspace's chosen project,
 * else the only one, else the first by name. A page that says what it is of needs none.
 */
export function usePageProject(
	ctx: UIContext,
	path: string,
	search: Readonly<Record<string, string>>,
	write = false,
): PageProject {
	const needed = needsProject(path);
	const requested = needed ? (search.project ?? "").trim() : "";
	const selected = useSelectedProject();
	const choices = useProjectCount();
	const list = useProjectList(ctx, needed);
	const projects = needed ? list.projects : [];
	const loaded = needed ? list.loaded : false;
	const listError = needed ? list.error : null;
	let project = "";
	let error = listError;
	let none = false;
	if (needed && loaded && listError === null) {
		if (requested !== "") {
			if (projects.some((one) => one.name === requested)) {
				project = requested;
			} else {
				// (The requested name is not repeated: it may be one the person may not see.)
				error = "That project isn't available. Choose another project.";
			}
		} else {
			const kept = projects.some((one) => one.name === selected) ? selected : "";
			project = kept !== "" ? kept : (projects[0]?.name ?? "");
			if (project === "") {
				none = true;
			}
		}
	}
	useEffect(() => {
		if (!write || !needed || !loaded || listError !== null) {
			return;
		}
		if (requested !== "" && projects.some((one) => one.name === requested)) {
			if (selected !== requested) {
				chooseProject(requested);
			}
			return;
		}
		if (requested !== "" || project === "" || choices <= 1) {
			return;
		}
		putProjectInAddress(project);
	}, [write, needed, loaded, listError, requested, project, projects, selected, choices]);
	if (!needed) {
		return NO_PAGE_PROJECT;
	}
	return { needed, project, projects, loaded, none, error };
}

/** One project a bare key was found in (45.39). */
export interface LocatedMatch {
	readonly project: string;
	readonly title: string;
}

/** What a bare link's key resolved to (45.39). */
export interface LocatedProject {
	/** The project its calls should name, or "" while it is being worked out or choosing. */
	readonly project: string;
	/** The projects it was found in (several: the page shows a short choice). */
	readonly matches: readonly LocatedMatch[];
	/** Every project the key was found in, whether or not a choice is shown. */
	readonly found: readonly LocatedMatch[];
	/** Whether there is more than one match to choose between. */
	readonly choosing: boolean;
	/** Whether the project list and the look-up have answered. */
	readonly loaded: boolean;
}

/**
 * The project a bare link to one key belongs to (45.39): the address's project when it has the
 * key, else the one project the key was found in; several are a short choice, and none leaves
 * the page as it was.
 */
export function useLocatedProject(
	ctx: UIContext,
	kind: "task" | "feature" | "question" | "action",
	key: string,
	search: Readonly<Record<string, string>>,
	failed = false,
): LocatedProject {
	const requested = (search.project ?? "").trim();
	const selected = useSelectedProject();
	const choices = useProjectCount();
	const list = useProjectList(ctx, true);
	const projects = list.projects;
	const [matches, setMatches] = useState<readonly LocatedMatch[]>([]);
	const [located, setLocated] = useState(false);
	const many = choices > 1;
	const initial = requested !== "" ? requested : selected;
	const immediate = key !== "" && initial !== "" && !failed;
	const needLookup = !immediate && key !== "" && many;
	useEffect(() => {
		if (!needLookup || !list.loaded || list.error !== null) {
			setLocated(false);
			setMatches([]);
			return;
		}
		// (A key is looked up over every project; without one there is nothing to look up.)
		let stopped = false;
		setLocated(false);
		void (async () => {
			try {
				const answer = asObject(await ctx.call("orch_locate", { kind, key }));
				const found: LocatedMatch[] = [];
				for (const item of asArray(answer.found)) {
					const one = asObject(item);
					const project = asText(one.project).trim();
					if (project !== "") {
						found.push({ project, title: asText(one.title).trim() || project });
					}
				}
				if (!stopped) {
					setMatches(found);
					setLocated(true);
				}
			} catch {
				if (!stopped) {
					setMatches([]);
					setLocated(true);
				}
			}
		})();
		return () => {
			stopped = true;
		};
	}, [ctx, kind, key, needLookup, list.loaded, list.error]);
	const knownSelected = projects.some((one) => one.name === selected) ? selected : "";
	const fallback = knownSelected !== "" ? knownSelected : (projects[0]?.name ?? "");
	let project = "";
	let choosing = false;
	let loaded = false;
	if (key !== "" && immediate) {
		project = initial;
		loaded = true;
	} else if (list.loaded && list.error !== null) {
		project = initial;
		loaded = true;
	} else if (list.loaded) {
		if (key === "" || !many) {
			project = initial !== "" ? initial : fallback;
			loaded = true;
		} else if (located) {
			loaded = true;
			if (matches.length === 1) {
				project = matches[0]?.project ?? "";
			} else if (matches.length > 1) {
				if (initial !== "" && matches.some((one) => one.project === initial)) {
					project = initial;
				} else {
					choosing = true;
				}
			} else {
				project = initial !== "" ? initial : fallback;
			}
		}
	}
	useEffect(() => {
		if (project === "" || projects.length <= 1 || choosing) {
			return;
		}
		chooseProject(project);
		putProjectInAddress(project);
	}, [project, projects.length, choosing]);
	return {
		project,
		matches: choosing ? matches : [],
		found: matches,
		choosing,
		loaded,
	};
}

/** Whether a read failed because the key is not there (not a network error), 45.39. */
export function isMissingError(error: string): boolean {
	return /There is no (task|feature|question|project|to-do|action)|isn't available|does not exist|doesn't exist|no such/i.test(
		error,
	);
}

/** The harnesses an agent may be given (29.6, 25.11). */
export function useRunners(ctx: UIContext): Refreshable<RunnersState> {
	const make = useCallback((inner: UIContext) => runnersStore(inner), []);
	return useLoaded(ctx, make, NO_RUNNERS);
}

/** The harnesses on every machine a chat may run on, plus local (29.12, 62.19). */
function runnersOnLocal(ctx: UIContext): Loaded<RunnersState> {
	return chatRunnersStore(ctx);
}

/** The harnesses a chat may start on: every machine, and local (29.12, 62.19). */
export function useChatRunners(ctx: UIContext): Refreshable<RunnersState> {
	return useLoaded(ctx, runnersOnLocal, NO_RUNNERS);
}

/** Every agent (29.6). */
export function useAgents(ctx: UIContext): Refreshable<AgentsState> {
	const make = useCallback(
		(inner: UIContext, start?: AgentsState) => agentsStore(inner, start),
		[],
	);
	return useLoaded(ctx, make, NO_AGENTS, AGENTS_KEPT_KEY);
}

/** The kept key of a model's page: everything that changes what it shows. */
export function modelActivityKeptKey(
	provider: string,
	name: string,
	kind: string,
	project: string,
	offset: number,
): string {
	return `model:${provider}:${name}:${kind}:${project}:${offset}`;
}

/** One model's activity (20.12), kept across visits while the tab is open. */
export function useModelActivity(
	ctx: UIContext,
	provider: string,
	name: string,
	kind: string,
	project: string,
	offset: number,
): Refreshable<ModelActivityState> {
	const make = useCallback(
		(inner: UIContext, start?: ModelActivityState) =>
			modelActivityStore(inner, provider, name, kind, project, offset, start),
		[provider, name, kind, project, offset],
	);
	return useLoaded(
		ctx,
		make,
		NO_MODEL_ACTIVITY,
		modelActivityKeptKey(provider, name, kind, project, offset),
	);
}

/** One agent, its queue and its project's rates (29.6). */
export function useAgent(ctx: UIContext, name: string): Refreshable<AgentState> {
	const make = useCallback(
		(inner: UIContext, start?: AgentState) => agentStore(inner, name, start),
		[name],
	);
	return useLoaded(ctx, make, NO_AGENT, `agent:${name}`);
}

/** The keys a chat's composer completes, before they are read. */
const NO_KEYS: readonly string[] = [];

/** The `field` of every item `name` answers, or nothing when it could not be asked. */
async function keysOf(
	ctx: UIContext,
	name: string,
	collection: string,
	field: string,
	project: string,
): Promise<string[]> {
	try {
		// (Each list operation answers its own collection: `tasks`, `features`, `questions`.)
		const answer = asObject(await ctx.call(name, project === "" ? {} : { project }));
		return asArray(answer[collection])
			.map((item) => asText(asObject(item)[field]))
			.filter((key) => key !== "");
	} catch {
		// (A key list that cannot be read is a completion with fewer keys, not an error.)
		return [];
	}
}

/**
 * The keys a chat's composer completes (29.12): the project's tasks, its features and the
 * questions asked of it. Read once when the panel opens — a chat is about the work, and the keys
 * are what a person names.
 */
export function useKeys(ctx: UIContext): readonly string[] {
	const page = usePageProject(ctx, "chat", {});
	const project = page.project;
	const ready = page.loaded && page.error === null;
	const [keys, setKeys] = useState<readonly string[]>(NO_KEYS);
	useEffect(() => {
		if (!ready) {
			return;
		}
		let stopped = false;
		const read = async (): Promise<void> => {
			const found = [
				...(await keysOf(ctx, "orch_list_tasks", "tasks", "key", project)),
				...(await keysOf(ctx, "orch_list_features", "features", "key", project)),
				...(await keysOf(ctx, "orch_list_questions", "questions", "key", project)),
			];
			if (!stopped) {
				setKeys([...new Set(found)]);
			}
		};
		void read();
		return () => {
			stopped = true;
		};
	}, [ctx, project, ready]);
	return keys;
}

/** The chat before it is read. */
const NO_CHAT: ChatState = {
	chats: [],
	chat: null,
	loaded: false,
	error: null,
	readError: null,
};

/** What a chat's panel is given: the state, and every write a person makes. */
export type ChatView = ChatState & {
	refresh(): Promise<void>;
	pick(chat: string): Promise<void>;
	draft(): Promise<void>;
	start(request: StartChat): Promise<void>;
	send(text: string, draft?: string): Promise<void>;
	answer(request: string, decision: Decision, message?: string): Promise<void>;
	end(): Promise<void>;
};

/**
 * The chat (29.12), read when the panel opens and again as its harness streams. Its writes are
 * the store's own (a chat's turn outlives the draw that asked for it), so they go through the
 * store the panel was made with, not a call per render.
 */
export function useChat(ctx: UIContext): ChatView {
	const [state, setState] = useState<ChatState>(NO_CHAT);
	const made = useRef<ChatStore | null>(null);
	useEffect(() => {
		const store = chatStore(ctx);
		made.current = store;
		const unsubscribe = store.store.subscribe(setState);
		setState(store.store.getState());
		void store.read();
		return () => {
			unsubscribe();
			store.stop();
			made.current = null;
		};
	}, [ctx]);
	return {
		...state,
		refresh: async () => {
			await made.current?.read();
		},
		pick: async (chat) => {
			await made.current?.pick(chat);
		},
		draft: async () => {
			await made.current?.draft();
		},
		start: async (request) => {
			await made.current?.start(request);
		},
		send: async (text, draft) => {
			await made.current?.send(text, draft);
		},
		answer: async (request, decision, message) => {
			await made.current?.answer(request, decision, message);
		},
		end: async () => {
			await made.current?.end();
		},
	};
}

/** A session before it is read. */
const NO_SESSION: SessionsState = { sessions: {}, error: null };

/** What a page showing one session is given: that session, and the store's state beside it. */
export type SessionView = Refreshable<SessionsState> & { readonly session: Session | null };

/**
 * One session (29.6), read when the page is drawn and again as its runner streams: the shell
 * publishes a line per event, and the store coalesces them into one read at a time.
 */
export function useSession(ctx: UIContext, session: string): SessionView {
	const make = useCallback(
		(inner: UIContext) => {
			const store = sessionsStore(inner);
			// (A page opened before its agent is read has no id yet: nothing to ask for.)
			if (session !== "") {
				void store.read(session);
			}
			return store;
		},
		[session],
	);
	const loaded = useLoaded(ctx, make, NO_SESSION);
	return { ...loaded, session: loaded.sessions[session] ?? null };
}

/**
 * Open the page a menu link is about to show, so that the click finds the page's own kept store
 * already reading. A page that works in a project is only warmed once one is chosen; the agents
 * page needs none.
 */
export function warmPage(ctx: UIContext, to: string, project: string): void {
	setKeptWorkspace(workspaceFromLocation() ?? "default");
	const path = to.split("?")[0] ?? "";
	if (path.endsWith("/agents")) {
		warmKept(ctx, AGENTS_KEPT_KEY, NO_AGENTS, (start) => agentsStore(ctx, start));
		return;
	}
	if (project === "") {
		return;
	}
	if (path.endsWith("/board")) {
		warmKept(ctx, boardKeptKey(project), NO_BOARD, (start) => boardStore(ctx, project, start));
	} else if (path.endsWith("/progress")) {
		warmKept(ctx, progressKeptKey(project, "6w"), NO_PROGRESS, (start) =>
			progressStore(ctx, project, "6w", start),
		);
	} else if (path.endsWith("/inbox") || path.endsWith("/merge") || path.endsWith("/actions")) {
		warmKept(ctx, inboxKeptKey(undefined, project), NO_INBOX, (start) =>
			inboxStore(ctx, undefined, project, start),
		);
	}
}
