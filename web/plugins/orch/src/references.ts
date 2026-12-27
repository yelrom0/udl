/**
 * ---------------
 * - references.ts -
 * ---------------
 *
 * What a text names (45.22): the candidates in it that could be a udl key, a GitHub pull,
 * commit, branch or file, and the one batched `orch_references` call that turns the ones udl
 * knows into links. Nothing is linked until udl answers: a dead link is worse than none.
 */

import type { JsonObject, JsonValue, UIContext } from "@udl/ui-sdk";
import { asArray, asObject, asText } from "./json";
import { projectHref } from "./stores/project";
import { workspaceHref } from "./workspace";

/** One reference as `orch_references` answers it. */
export interface Reference {
	readonly ref: string;
	readonly kind: string;
	readonly key: string;
	readonly title: string;
	readonly state: string;
	readonly url: string;
	readonly project: string;
	readonly summary: string | null;
	readonly assignee: string | null;
	readonly size: string | null;
	readonly updatedAt: string | null;
	readonly checks: string | null;
	readonly review: string | null;
}

/** What one candidate in a text is: its place in the text and what to ask about. */
export interface Candidate {
	readonly start: number;
	readonly end: number;
	readonly ref: string;
}

interface Span extends Candidate {
	readonly priority: number;
}

const URLS = [
	/(?:https?:\/\/)(?:www\.)?github\.com\/[^\s<>"'`]+/g,
	/\budl:(?:task|feature|question|action|agent)\/[^\s<>"'`]+/g,
];
const BRANCH =
	/(?<![\w/.-])(?:feat|fix|test|docs|chore|refactor|release)\/[A-Za-z0-9][A-Za-z0-9._/-]*/g;
const TASK = /(?<![\w.$])(?:[A-Z][A-Z0-9_]*-\d+(?:\.\d+)+|\d{2,}\.[1-9]\d*)(?![\w-]|\.\d)/g;
const KEY = /(?<![\w-])[QAF]-[1-9]\d*(?![\w-]|\.\d)/g;
const NUMBER = /(?<![\w/#])#\d+\b/g;
const COMMIT = /(?<![\w-])[0-9a-fA-F]{7,40}(?![\w-])/g;
const FILE =
	/(?<![\w/.-])(?:[A-Za-z0-9_.-]+\/)+[A-Za-z0-9_.-]+\.[A-Za-z0-9]+(?::\d+(?:-\d+)?)?(?![\w/-]|\.[A-Za-z0-9]|:\d)/g;
const FEATURE = /\bfeature[ \t]+(\d+)\b/gi;

/** Drop punctuation that ends a sentence, not the address itself. */
function trimmed(value: string): string {
	return value.replace(/[.,;:!?)\]]+$/u, "");
}

function push(spans: Span[], match: RegExpExecArray, priority: number, ref = match[0]): void {
	const value = priority <= 1 ? trimmed(ref) : ref;
	if (value === "") {
		return;
	}
	const start = match.index + match[0].indexOf(value);
	spans.push({ start, end: start + value.length, ref: value, priority });
}

function allSpans(text: string): Span[] {
	const spans: Span[] = [];
	for (const pattern of URLS) {
		for (const match of text.matchAll(pattern)) {
			push(spans, match, 0);
		}
	}
	for (const match of text.matchAll(BRANCH)) {
		push(spans, match, 1, trimmed(match[0]));
	}
	for (const match of text.matchAll(FILE)) {
		push(spans, match, 2);
	}
	for (const match of text.matchAll(TASK)) {
		push(spans, match, 3);
	}
	for (const match of text.matchAll(KEY)) {
		push(spans, match, 4);
	}
	for (const match of text.matchAll(NUMBER)) {
		push(spans, match, 5);
	}
	for (const match of text.matchAll(COMMIT)) {
		if (/[0-9]/u.test(match[0]) && /[a-fA-F]/u.test(match[0])) {
			push(spans, match, 6);
		}
	}
	for (const match of text.matchAll(FEATURE)) {
		const digits = match[1];
		if (digits !== undefined) {
			const at = match.index + match[0].lastIndexOf(digits);
			spans.push({ start: at, end: at + digits.length, ref: digits, priority: 7 });
		}
	}
	return spans;
}

/** The references a plain text holds, in order, without overlaps. */
export function findReferences(text: string): readonly Candidate[] {
	const spans = allSpans(text).sort(
		(left, right) =>
			left.start - right.start ||
			left.priority - right.priority ||
			right.end - right.start - (left.end - left.start),
	);
	const chosen: Span[] = [];
	let end = -1;
	for (const span of spans) {
		if (span.start < end) {
			continue;
		}
		chosen.push(span);
		end = span.end;
	}
	return chosen.map(({ start, end: stop, ref }) => ({ start, end: stop, ref }));
}

/** Whether `text` is one candidate on its own (an inline code's whole text). */
export function wholeCandidate(text: string): string | null {
	const value = text.trim();
	if (value === "") {
		return null;
	}
	if (/^\d+$/u.test(value)) {
		return value;
	}
	const found = findReferences(value);
	if (found.length === 1 && found[0]?.start === 0 && found[0].end === value.length) {
		return value;
	}
	return null;
}

/** The refs `answer` says were not looked up this time (the budget, the time or a failure). */
export function laterOf(answer: JsonValue): ReadonlySet<string> {
	const later = new Set<string>();
	for (const item of asArray(asObject(answer).later)) {
		const ref = asText(item);
		if (ref !== "") {
			later.add(ref);
		}
	}
	return later;
}

/** The references `answer` carries, as objects a page reads. */
export function referencesOf(answer: JsonValue): readonly Reference[] {
	const found: Reference[] = [];
	for (const item of asArray(asObject(answer).refs)) {
		const one = asObject(item);
		const ref = asText(one.ref);
		if (ref === "") {
			continue;
		}
		const optional = (value: JsonValue | undefined): string | null => {
			const text = asText(value);
			return text === "" ? null : text;
		};
		found.push({
			ref,
			kind: asText(one.kind),
			key: asText(one.key),
			title: asText(one.title),
			state: asText(one.state),
			url: asText(one.url),
			project: asText(one.project),
			summary: optional(one.summary),
			assignee: optional(one.assignee),
			size: optional(one.size),
			updatedAt: optional(one.updated_at),
			checks: optional(one.checks),
			review: optional(one.review),
		});
	}
	return found;
}

interface Waiter {
	readonly refs: readonly string[];
	readonly resolve: (found: ReadonlyMap<string, Reference>) => void;
	readonly onAnswer: ((found: ReadonlyMap<string, Reference>) => void) | undefined;
}

type Group = "udl" | "github";

interface KnownEntry {
	readonly value: Reference | null;
	/** Which group's cache entry this is: udl's own refs or GitHub's. */
	readonly group: Group;
	/** The project the entry was asked for (a notice of that project clears it). */
	readonly project: string;
	/** When a `later` ref may be asked again (it is not kept as "not there"). */
	readonly retryAfter?: number;
	/** When the entry stops being trusted (GitHub's answers and missing refs, 5 minutes). */
	readonly expiresAt?: number;
}

interface Batch {
	readonly project: string;
	readonly repo: string;
	readonly group: Group;
	readonly refs: Set<string>;
	readonly waiters: Waiter[];
	timer: number | null;
}

interface RetryBatch {
	readonly project: string;
	readonly repo: string;
	readonly group: Group;
	readonly refs: Set<string>;
	readonly callbacks: Set<(found: ReadonlyMap<string, Reference>) => void>;
	timer: number | null;
}

const BATCH_MS = 50;
const MAX_BATCH = 200;
const DEFERRED_RETRY_MS = 60_000;
const RETRY_PAUSES_MS = [500, 1_500] as const;
const STALE_MS = 5 * 60_000;
const REFRESH_MS = 300;
const CHANGE_KINDS = ["orch_task", "orch_feature", "orch_question", "orch_action", "orch_link"];
const batches = new WeakMap<UIContext, Map<string, Batch>>();
const retryBatches = new WeakMap<UIContext, Map<string, RetryBatch>>();
const retryCounts = new WeakMap<UIContext, Map<string, number>>();
const known = new WeakMap<UIContext, Map<string, KnownEntry>>();
const watched = new WeakSet<UIContext>();
const refreshTimers = new WeakMap<UIContext, Map<string, number>>();
const projectListeners = new WeakMap<UIContext, Map<string, Set<() => void>>>();
const hiddenPending = new Map<UIContext, Set<string>>();
let visibilityWatched = false;

function onVisibility(): void {
	if (typeof document !== "undefined" && document.visibilityState === "hidden") {
		return;
	}
	const waiting = [...hiddenPending.entries()];
	hiddenPending.clear();
	stopVisibilityWatch();
	for (const [ctx, projects] of waiting) {
		for (const project of projects) {
			scheduleRefresh(ctx, project);
		}
	}
}

function startVisibilityWatch(): void {
	if (visibilityWatched || typeof document === "undefined") {
		return;
	}
	visibilityWatched = true;
	document.addEventListener("visibilitychange", onVisibility);
}

function stopVisibilityWatch(): void {
	if (!visibilityWatched || typeof document === "undefined" || hiddenPending.size > 0) {
		return;
	}
	visibilityWatched = false;
	document.removeEventListener("visibilitychange", onVisibility);
}

function projectOfResource(resource: string): string | null {
	const body = resource.slice(resource.indexOf(":") + 1);
	const project = body.split("/")[0] ?? "";
	return project === "" ? null : project;
}

function listenersFor(ctx: UIContext): Map<string, Set<() => void>> {
	let found = projectListeners.get(ctx);
	if (found === undefined) {
		found = new Map();
		projectListeners.set(ctx, found);
	}
	return found;
}

function scheduleRefresh(ctx: UIContext, project: string): void {
	const listeners = listenersFor(ctx).get(project);
	if (listeners === undefined || listeners.size === 0) {
		return;
	}
	if (typeof document !== "undefined" && document.visibilityState === "hidden") {
		let waiting = hiddenPending.get(ctx);
		if (waiting === undefined) {
			waiting = new Set();
			hiddenPending.set(ctx, waiting);
		}
		waiting.add(project);
		startVisibilityWatch();
		return;
	}
	let timers = refreshTimers.get(ctx);
	if (timers === undefined) {
		timers = new Map();
		refreshTimers.set(ctx, timers);
	}
	if (timers.has(project)) {
		return;
	}
	const timer = window.setTimeout(() => {
		timers.delete(project);
		for (const listener of [...(listenersFor(ctx).get(project) ?? [])]) {
			try {
				listener();
			} catch {
				// (One page's listener failing is not another's.)
			}
		}
	}, REFRESH_MS);
	timers.set(project, timer);
}

/** Ask `listener` again after a change notice clears `project`'s references, combined over 300 ms. */
export function onReferencesChanged(
	ctx: UIContext,
	project: string,
	listener: () => void,
): () => void {
	watch(ctx);
	const byProject = listenersFor(ctx);
	let listeners = byProject.get(project);
	if (listeners === undefined) {
		listeners = new Set();
		byProject.set(project, listeners);
	}
	listeners.add(listener);
	return () => {
		listeners.delete(listener);
		if (listeners.size === 0) {
			byProject.delete(project);
			const waiting = hiddenPending.get(ctx);
			if (waiting !== undefined) {
				waiting.delete(project);
				if (waiting.size === 0) {
					hiddenPending.delete(ctx);
				}
				stopVisibilityWatch();
			}
		}
	};
}

function watch(ctx: UIContext): void {
	if (watched.has(ctx)) {
		return;
	}
	watched.add(ctx);
	ctx.changes(CHANGE_KINDS, (change) => {
		const cache = knownFor(ctx);
		const wildcard = change.kind === "*" || change.resource === "*" || change.workspace === "*";
		const project = wildcard ? null : projectOfResource(change.resource);
		if (!wildcard && project === null) {
			return;
		}
		const counts = retryCounts.get(ctx);
		for (const [key, entry] of cache) {
			if (entry.group !== "udl") {
				continue;
			}
			if (wildcard || entry.project === project) {
				cache.delete(key);
				counts?.delete(key);
			}
		}
		clearRetryBatches(ctx, wildcard ? null : project);
		if (wildcard) {
			if (counts !== undefined) {
				counts.clear();
			}
			for (const name of listenersFor(ctx).keys()) {
				scheduleRefresh(ctx, name);
			}
		} else if (project !== null) {
			scheduleRefresh(ctx, project);
		}
	});
}

function knownFor(ctx: UIContext): Map<string, KnownEntry> {
	let cache = known.get(ctx);
	if (cache === undefined) {
		cache = new Map();
		known.set(ctx, cache);
	}
	return cache;
}

function retryCountsFor(ctx: UIContext): Map<string, number> {
	let counts = retryCounts.get(ctx);
	if (counts === undefined) {
		counts = new Map();
		retryCounts.set(ctx, counts);
	}
	return counts;
}

function clearRetry(ctx: UIContext, key: string): void {
	retryCounts.get(ctx)?.delete(key);
}

function clearRetryBatches(ctx: UIContext, project: string | null): void {
	const byKey = retryBatches.get(ctx);
	if (byKey === undefined) {
		return;
	}
	for (const [key, retry] of byKey) {
		if (project === null || retry.project === project) {
			if (retry.timer !== null) {
				window.clearTimeout(retry.timer);
			}
			byKey.delete(key);
		}
	}
}

function scheduleLaterRetry(
	ctx: UIContext,
	project: string,
	repo: string,
	group: Group,
	refs: readonly string[],
	round: number,
	callbacks: readonly ((found: ReadonlyMap<string, Reference>) => void)[],
): void {
	if (refs.length === 0) {
		return;
	}
	const batchKey = `${project}\u0000${repo}\u0000${group}`;
	let byKey = retryBatches.get(ctx);
	if (byKey === undefined) {
		byKey = new Map();
		retryBatches.set(ctx, byKey);
	}
	let retry = byKey.get(batchKey);
	if (retry === undefined) {
		retry = { project, repo, group, refs: new Set(), callbacks: new Set(), timer: null };
		byKey.set(batchKey, retry);
	}
	for (const ref of refs) {
		retry.refs.add(ref);
	}
	for (const callback of callbacks) {
		retry.callbacks.add(callback);
	}
	if (retry.timer !== null) {
		return;
	}
	const pause = RETRY_PAUSES_MS[Math.min(Math.max(round - 1, 0), RETRY_PAUSES_MS.length - 1)];
	retry.timer = window.setTimeout(() => {
		const current = byKey.get(batchKey);
		if (current === undefined) {
			return;
		}
		byKey.delete(batchKey);
		current.timer = null;
		const asked = [...current.refs];
		const waiting = [...current.callbacks];
		const cache = knownFor(ctx);
		for (const ref of asked) {
			cache.delete(keyOf(current.project, current.repo, ref));
		}
		void requestReferences(ctx, current.project, current.repo, asked, (found) => {
			for (const callback of waiting) {
				try {
					callback(found);
				} catch {
					// (A page that went away while the answer came is not a failed request.)
				}
			}
		});
	}, pause ?? RETRY_PAUSES_MS[0]);
}

function keyOf(project: string, repo: string, ref: string): string {
	return `${project}\u0000${repo}\u0000${ref}`;
}

function groupOf(ref: string): Group {
	if (
		ref.startsWith("udl:") ||
		/^\d+$/u.test(ref) ||
		/^(?:[A-Z][A-Z0-9_]*-\d+(?:\.\d+)+|\d{2,}\.[1-9]\d*)$/u.test(ref) ||
		/^[QAF]-[1-9]\d*$/u.test(ref)
	) {
		return "udl";
	}
	return "github";
}

async function flush(ctx: UIContext, batch: Batch): Promise<void> {
	const found = new Map<string, Reference>();
	const later = new Set<string>();
	const answered = new Set<string>();
	const all = [...batch.refs];
	for (let start = 0; start < all.length; start += MAX_BATCH) {
		const chunk = all.slice(start, start + MAX_BATCH);
		const request: JsonObject = { project: batch.project, refs: chunk };
		if (batch.repo !== "") {
			request.repo = batch.repo;
		}
		try {
			const answer = await ctx.call("orch_references", request);
			for (const one of referencesOf(answer)) {
				found.set(one.ref, one);
			}
			for (const ref of laterOf(answer)) {
				later.add(ref);
			}
			for (const ref of chunk) {
				answered.add(ref);
			}
		} catch {
			// (GitHub or udl down: the text stays text; the next draw may ask again.)
		}
	}
	const cache = knownFor(ctx);
	const counts = retryCountsFor(ctx);
	const retryAfter = Date.now() + DEFERRED_RETRY_MS;
	const retryRefs: string[] = [];
	let retryRound = 1;
	for (const ref of batch.refs) {
		if (!answered.has(ref)) {
			continue;
		}
		const key = keyOf(batch.project, batch.repo, ref);
		const group = groupOf(ref);
		const one = found.get(ref);
		const expiresAt = Date.now() + STALE_MS;
		if (one !== undefined) {
			counts.delete(key);
			cache.set(key, {
				value: one,
				group,
				project: batch.project,
				...(group === "github" ? { expiresAt } : {}),
			});
		} else if (later.has(ref)) {
			const count = counts.get(key) ?? 0;
			if (count < RETRY_PAUSES_MS.length) {
				retryRefs.push(ref);
				retryRound = Math.max(retryRound, count + 1);
				counts.set(key, count + 1);
			}
			cache.set(key, {
				value: null,
				group,
				project: batch.project,
				retryAfter,
				expiresAt,
			});
		} else {
			counts.delete(key);
			cache.set(key, { value: null, group, project: batch.project, expiresAt });
		}
	}
	if (retryRefs.length > 0) {
		const retrySet = new Set(retryRefs);
		const callbacks: ((found: ReadonlyMap<string, Reference>) => void)[] = [];
		for (const waiter of batch.waiters) {
			if (
				waiter.onAnswer !== undefined &&
				waiter.refs.some((ref) => retrySet.has(ref)) &&
				!callbacks.includes(waiter.onAnswer)
			) {
				callbacks.push(waiter.onAnswer);
			}
		}
		scheduleLaterRetry(
			ctx,
			batch.project,
			batch.repo,
			batch.group,
			retryRefs,
			retryRound,
			callbacks,
		);
	}
	for (const waiter of batch.waiters) {
		const result = new Map<string, Reference>();
		for (const ref of waiter.refs) {
			const one = found.get(ref);
			if (one !== undefined) {
				result.set(ref, one);
			}
		}
		waiter.resolve(result);
	}
}

/**
 * The references udl knows among `refs`, asked in one call per page (a short queue joins every
 * text drawn together), and never asked again once known. udl's own refs and GitHub's go in
 * separate calls, in pieces of 200, so a slow GitHub does not hold up udl's links; a failed
 * call answers nothing, and what was known before stays known.
 */
export function requestReferences(
	ctx: UIContext,
	project: string,
	repo: string,
	refs: readonly string[],
	onAnswer?: (found: ReadonlyMap<string, Reference>) => void,
): Promise<ReadonlyMap<string, Reference>> {
	watch(ctx);
	const wanted = [...new Set(refs.filter((ref) => ref !== ""))];
	const result = new Map<string, Reference>();
	const cache = knownFor(ctx);
	const now = Date.now();
	const missing: Record<Group, string[]> = { udl: [], github: [] };
	for (const ref of wanted) {
		const key = keyOf(project, repo, ref);
		const cached = cache.get(key);
		if (cached !== undefined && cached.expiresAt !== undefined && cached.expiresAt <= now) {
			cache.delete(key);
			clearRetry(ctx, key);
		}
		const live = cache.get(key);
		if (live === undefined) {
			missing[groupOf(ref)].push(ref);
		} else if (live.value !== null) {
			result.set(ref, live.value);
		} else if (live.retryAfter !== undefined && live.retryAfter <= now) {
			clearRetry(ctx, key);
			missing[groupOf(ref)].push(ref);
		}
	}
	let byKey = batches.get(ctx);
	if (byKey === undefined) {
		byKey = new Map();
		batches.set(ctx, byKey);
	}
	const waiting: Promise<ReadonlyMap<string, Reference>>[] = [];
	for (const group of ["udl", "github"] as const) {
		const groupRefs = missing[group];
		if (groupRefs.length === 0) {
			continue;
		}
		const batchKey = `${project}\u0000${repo}\u0000${group}`;
		let batch = byKey.get(batchKey);
		if (batch === undefined) {
			batch = { project, repo, group, refs: new Set(), waiters: [], timer: null };
			byKey.set(batchKey, batch);
		}
		for (const ref of groupRefs) {
			batch.refs.add(ref);
		}
		const current = batch;
		waiting.push(
			new Promise((resolve) => {
				current.waiters.push({ refs: groupRefs, resolve, onAnswer });
				if (current.timer === null) {
					current.timer = window.setTimeout(() => {
						current.timer = null;
						byKey.delete(batchKey);
						void flush(ctx, current);
					}, BATCH_MS);
				}
			}),
		);
	}
	if (waiting.length === 0) {
		return Promise.resolve(result);
	}
	return Promise.all(
		waiting.map((promise) =>
			promise.then((map) => {
				for (const [ref, one] of map) {
					result.set(ref, one);
				}
				if (onAnswer !== undefined) {
					try {
						onAnswer(new Map(result));
					} catch {
						// (A page that went away while the answer came is not a failed request.)
					}
				}
			}),
		),
	).then(() => result);
}

const OWN_PAGES: Readonly<Record<string, string>> = {
	task: "tasks",
	feature: "features",
	question: "questions",
	action: "actions",
	agent: "agents",
};

/** Where a `udl:` URL goes, in the tab, with the project in the address (as `KeyLink`). */
export function ownHref(url: string, fallbackProject: string): string | null {
	if (!url.startsWith("udl:")) {
		return null;
	}
	const pieces = url
		.slice(4)
		.split("/")
		.filter((piece) => piece !== "");
	const kind = pieces[0] ?? "";
	const page = OWN_PAGES[kind];
	if (page === undefined) {
		return null;
	}
	if (kind === "agent") {
		const key = pieces.slice(1).join("/");
		if (key === "") {
			return null;
		}
		return workspaceHref(`/ui/p/orch/${page}/${encodeURIComponent(key)}`);
	}
	if (pieces.length < 3) {
		return null;
	}
	const project = pieces[1] ?? fallbackProject;
	const key = pieces.slice(2).join("/");
	const encoded = encodeURIComponent(key);
	return projectHref(
		kind === "action" ? `/ui/p/orch/${page}#${encoded}` : `/ui/p/orch/${page}/${encoded}`,
		project,
	);
}

function anchorFor(reference: Reference, fallbackProject: string): HTMLAnchorElement | null {
	const own = ownHref(reference.url, reference.project || fallbackProject);
	const external = reference.url.startsWith("https://github.com/");
	if (own === null && !external) {
		return null;
	}
	const anchor = document.createElement("a");
	if (own !== null) {
		anchor.className = "link link-hover";
		anchor.setAttribute("href", own);
	} else {
		anchor.className = "link";
		anchor.setAttribute("href", reference.url);
		anchor.setAttribute("target", "_blank");
		anchor.setAttribute("rel", "noopener noreferrer");
	}
	if (reference.title !== "") {
		anchor.setAttribute("title", reference.title);
	}
	anchor.setAttribute("data-reference", reference.kind);
	anchor.setAttribute("data-ref", reference.ref);
	return anchor;
}

function skipped(element: Element | null): boolean {
	if (element === null) {
		return true;
	}
	return (
		element.closest(
			"a, pre, code, h1, h2, h3, h4, h5, h6, script, style, textarea, button, .udl-code",
		) !== null
	);
}

/**
 * Turn the candidates in `root` that `found` knows into links, after the text is already drawn:
 * plain text nodes and whole inline code, never inside a link, a code block or a heading.
 */
export function linkReferences(
	root: HTMLElement,
	found: ReadonlyMap<string, Reference>,
	project: string,
): void {
	for (const anchor of Array.from(root.querySelectorAll("a[data-ref]"))) {
		const reference = found.get(anchor.getAttribute("data-ref") ?? "");
		if (reference === undefined) {
			continue;
		}
		if (reference.title !== "") {
			anchor.setAttribute("title", reference.title);
		} else {
			anchor.removeAttribute("title");
		}
	}
	const nodes: Text[] = [];
	const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
	for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) {
		if (node instanceof Text && !skipped(node.parentElement)) {
			nodes.push(node);
		}
	}
	for (const node of nodes) {
		const text = node.data;
		const candidates = findReferences(text);
		if (candidates.length === 0) {
			continue;
		}
		const fragment = document.createDocumentFragment();
		let at = 0;
		let changed = false;
		for (const candidate of candidates) {
			const reference = found.get(candidate.ref);
			if (reference === undefined) {
				continue;
			}
			const anchor = anchorFor(reference, project);
			if (anchor === null) {
				continue;
			}
			changed = true;
			if (candidate.start > at) {
				fragment.appendChild(document.createTextNode(text.slice(at, candidate.start)));
			}
			anchor.textContent = text.slice(candidate.start, candidate.end);
			fragment.appendChild(anchor);
			at = candidate.end;
		}
		if (!changed) {
			continue;
		}
		if (at < text.length) {
			fragment.appendChild(document.createTextNode(text.slice(at)));
		}
		node.replaceWith(fragment);
	}
	for (const code of Array.from(root.querySelectorAll("code"))) {
		if (code.closest("pre, a, h1, h2, h3, h4, h5, h6") !== null) {
			continue;
		}
		const candidate = wholeCandidate(code.textContent ?? "");
		if (candidate === null) {
			continue;
		}
		const reference = found.get(candidate);
		if (reference === undefined) {
			continue;
		}
		const anchor = anchorFor(reference, project);
		if (anchor === null) {
			continue;
		}
		code.classList.remove("udl-inline-copy", "udl-inline-copied");
		code.removeAttribute("role");
		code.removeAttribute("tabindex");
		code.replaceWith(anchor);
		anchor.appendChild(code);
	}
}

/** What a Markdown text can ask for: the unique candidates it holds. */
export function candidateRefs(root: HTMLElement): readonly string[] {
	const refs = new Set<string>();
	const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
	for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) {
		if (!(node instanceof Text) || skipped(node.parentElement)) {
			continue;
		}
		for (const candidate of findReferences(node.data)) {
			refs.add(candidate.ref);
		}
	}
	for (const code of Array.from(root.querySelectorAll("code"))) {
		if (code.closest("pre, a, h1, h2, h3, h4, h5, h6") !== null) {
			continue;
		}
		const candidate = wholeCandidate(code.textContent ?? "");
		if (candidate !== null) {
			refs.add(candidate);
		}
	}
	for (const anchor of Array.from(root.querySelectorAll("a[data-reference]"))) {
		const stored = anchor.getAttribute("data-ref");
		const candidate = stored ?? wholeCandidate(anchor.textContent ?? "");
		if (candidate !== null && candidate !== "") {
			refs.add(candidate);
		}
	}
	return [...refs];
}
