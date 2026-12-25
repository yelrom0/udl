import type { UIContext } from "@udl/ui-sdk";
import { useCallback, useEffect, useRef, useState } from "react";
import { questionCrumbs } from "../crumbs";
import { usePageProject } from "../hooks";
import { asObject, asText, messageOf } from "../json";
import { type QuestionThread, questionThreadOf } from "../model";
import { Page, Said } from "../page";
import { projectQuery } from "../stores/project";
import { QuestionThreadView } from "./thread";

/** The code in an error's `info`, read as the JSON object udl sends (empty when there is none). */
function errorCode(error: unknown): string {
	if (typeof error !== "object" || error === null || !("info" in error)) {
		return "";
	}
	const info = error.info;
	if (typeof info !== "object" || info === null || Array.isArray(info)) {
		return "";
	}
	const fields: Record<string, string | number | boolean | null> = {};
	for (const [key, field] of Object.entries(info)) {
		if (
			typeof field === "string" ||
			typeof field === "number" ||
			typeof field === "boolean" ||
			field === null
		) {
			fields[key] = field;
		}
	}
	return asText(asObject(fields).code);
}

/** Whether a failed read says the question does not exist (udl's code and status, not words). */
function missingQuestion(error: unknown): boolean {
	if (typeof error !== "object" || error === null) {
		return false;
	}
	return "status" in error && error.status === 404 && errorCode(error) === "does_not_exist";
}

/**
 * One question, read for its thread (29.7): what was asked, what it is about, what has been said,
 * the answer, the follow-ups and the outcome.
 */
export function QuestionPageView({
	ctx,
	questionKey,
	search,
}: {
	readonly ctx: UIContext;
	readonly questionKey: string;
	readonly search: Readonly<Record<string, string>>;
}) {
	const page = usePageProject(ctx, "questions/$key", search);
	const ready = page.loaded && page.error === null;
	const [found, setFound] = useState<QuestionThread | null>(null);
	const [error, setError] = useState<string | null>(null);
	const liveProject = useRef(page.project);
	liveProject.current = page.project;
	const openedWith = useRef<string | null>(null);
	if (ready && openedWith.current === null) {
		openedWith.current = page.project;
	}

	const read = useCallback(async (): Promise<void> => {
		if (!ready) {
			return;
		}
		const asked = page.project;
		try {
			const value = await ctx.call("orch_get_question", {
				key: questionKey,
				project: asked,
			});
			if (liveProject.current === asked) {
				setFound(questionThreadOf(value));
				setError(null);
			}
		} catch (failure) {
			if (liveProject.current === asked) {
				const said = messageOf(failure);
				if (asked !== "" && asked !== openedWith.current && missingQuestion(failure)) {
					ctx.navigate?.(`/p/orch/questions${projectQuery(asked)}`);
					return;
				}
				setError(said);
			}
		}
	}, [ctx, questionKey, page.project, ready]);

	useEffect(() => {
		setFound(null);
		setError(null);
		void read();
	}, [read]);

	const shownError = page.error ?? error;
	if (shownError !== null) {
		return (
			<Page ctx={ctx} crumbs={questionCrumbs(questionKey, null)} title="Q&A">
				<p className="text-error" role="alert">
					{shownError}
				</p>
			</Page>
		);
	}
	if (found === null) {
		return (
			<Page ctx={ctx} crumbs={questionCrumbs(questionKey, null)} title="Q&A">
				<Said>Reading the question…</Said>
			</Page>
		);
	}

	return (
		<Page ctx={ctx} crumbs={questionCrumbs(questionKey, found.question.title)} title="Q&A">
			<QuestionThreadView ctx={ctx} found={found} project={found.question.project} refresh={read} />
		</Page>
	);
}
