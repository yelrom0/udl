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
import { projectQuery } from "./stores/project";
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
}

interface Batch {
	readonly project: string;
	readonly repo: string;
	readonly refs: Set<string>;
	readonly waiters: Waiter[];
	timer: number | null;
}

const BATCH_MS = 50;
const batches = new WeakMap<UIContext, Map<string, Batch>>();
const known = new WeakMap<UIContext, Map<string, Reference | null>>();

function knownFor(ctx: UIContext): Map<string, Reference | null> {
	let cache = known.get(ctx);
	if (cache === undefined) {
		cache = new Map();
		known.set(ctx, cache);
	}
	return cache;
}

function keyOf(project: string, repo: string, ref: string): string {
	return `${project}\u0000${repo}\u0000${ref}`;
}

async function flush(ctx: UIContext, batch: Batch): Promise<void> {
	const request: JsonObject = {
		project: batch.project,
		refs: [...batch.refs],
	};
	if (batch.repo !== "") {
		request.repo = batch.repo;
	}
	const found = new Map<string, Reference>();
	let answered = false;
	try {
		const answer = await ctx.call("orch_references", request);
		for (const one of referencesOf(answer)) {
			found.set(one.ref, one);
		}
		answered = true;
	} catch {
		// (GitHub or udl down: the text stays text; the next draw may ask again.)
	}
	if (answered) {
		const cache = knownFor(ctx);
		for (const ref of batch.refs) {
			cache.set(keyOf(batch.project, batch.repo, ref), found.get(ref) ?? null);
		}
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
 * text drawn together), and never asked again once known. A failed call answers nothing.
 */
export function requestReferences(
	ctx: UIContext,
	project: string,
	repo: string,
	refs: readonly string[],
): Promise<ReadonlyMap<string, Reference>> {
	const wanted = [...new Set(refs.filter((ref) => ref !== ""))];
	const result = new Map<string, Reference>();
	const cache = knownFor(ctx);
	const missing: string[] = [];
	for (const ref of wanted) {
		const cached = cache.get(keyOf(project, repo, ref));
		if (cached === undefined) {
			missing.push(ref);
		} else if (cached !== null) {
			result.set(ref, cached);
		}
	}
	if (missing.length === 0) {
		return Promise.resolve(result);
	}
	let byKey = batches.get(ctx);
	if (byKey === undefined) {
		byKey = new Map();
		batches.set(ctx, byKey);
	}
	const batchKey = `${project}\u0000${repo}`;
	let batch = byKey.get(batchKey);
	if (batch === undefined) {
		batch = { project, repo, refs: new Set(), waiters: [], timer: null };
		byKey.set(batchKey, batch);
	}
	for (const ref of missing) {
		batch.refs.add(ref);
	}
	const current = batch;
	return new Promise((resolve) => {
		current.waiters.push({ refs: wanted, resolve });
		if (current.timer === null) {
			current.timer = window.setTimeout(() => {
				current.timer = null;
				byKey.delete(batchKey);
				void flush(ctx, current);
			}, BATCH_MS);
		}
	});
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
	const path = kind === "action" ? `/ui/p/orch/${page}` : `/ui/p/orch/${page}/${encoded}`;
	const query = project !== "" ? projectQuery(project) : "";
	const hash = kind === "action" ? `#${encoded}` : "";
	return `${workspaceHref(path)}${query}${hash}`;
}

function anchorFor(reference: Reference, fallbackProject: string): HTMLAnchorElement {
	const anchor = document.createElement("a");
	const own = ownHref(reference.url, reference.project || fallbackProject);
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
	const nodes: Text[] = [];
	const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
	for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) {
		if (node instanceof Text && !skipped(node.parentElement)) {
			nodes.push(node);
		}
	}
	for (const node of nodes) {
		const text = node.textContent ?? "";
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
			changed = true;
			if (candidate.start > at) {
				fragment.appendChild(document.createTextNode(text.slice(at, candidate.start)));
			}
			const anchor = anchorFor(reference, project);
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
		for (const candidate of findReferences(node.textContent ?? "")) {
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
	return [...refs];
}
