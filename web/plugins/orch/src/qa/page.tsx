import type { UIContext } from "@udl/ui-sdk";
import { useCallback, useEffect, useRef, useState } from "react";
import { questionCrumbs } from "../crumbs";
import { useLocatedProject, usePageProject } from "../hooks";
import { codeOf, messageOf } from "../json";
import { LocatedChoice } from "../located";
import { type QuestionThread, questionThreadOf } from "../model";
import { Page, Said } from "../page";
import { projectQuery } from "../stores/project";
import { QuestionThreadView } from "./thread";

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
	const [found, setFound] = useState<QuestionThread | null>(null);
	const [error, setError] = useState<string | null>(null);
	const [errorCode, setErrorCode] = useState<string | null>(null);
	const [failedKey, setFailedKey] = useState("");
	const attempt = `question:${questionKey}:${(search.project ?? "").trim()}`;
	const failed = failedKey === attempt;
	const page = usePageProject(ctx, "questions/$key", search);
	const located = useLocatedProject(ctx, "question", questionKey, search, failed);
	const ready =
		page.loaded &&
		page.error === null &&
		located.loaded &&
		!located.choosing &&
		located.project !== "";
	const project = page.error !== null ? "" : located.project;
	useEffect(() => {
		if (error !== null && found === null && errorCode === "does_not_exist") {
			setFailedKey(attempt);
		}
	}, [error, found, errorCode, attempt]);
	const liveProject = useRef(project);
	liveProject.current = project;
	const openedWith = useRef<string | null>(null);
	if (ready && openedWith.current === null) {
		openedWith.current = project;
	}

	const read = useCallback(async (): Promise<void> => {
		if (!ready) {
			return;
		}
		const asked = project;
		try {
			const value = await ctx.call("orch_get_question", {
				key: questionKey,
				project: asked,
			});
			if (liveProject.current === asked) {
				setFound(questionThreadOf(value));
				setError(null);
				setErrorCode(null);
			}
		} catch (failure) {
			if (liveProject.current === asked) {
				const said = messageOf(failure);
				const code = codeOf(failure);
				const status =
					typeof failure === "object" &&
					failure !== null &&
					"status" in failure &&
					typeof failure.status === "number"
						? failure.status
						: null;
				if (
					asked !== "" &&
					asked !== openedWith.current &&
					code === "does_not_exist" &&
					status === 404
				) {
					ctx.navigate?.(`/p/orch/questions${projectQuery(asked)}`);
					return;
				}
				setError(said);
				setErrorCode(code);
			}
		}
	}, [ctx, questionKey, project, ready]);

	useEffect(() => {
		setFound(null);
		setError(null);
		setErrorCode(null);
		void read();
	}, [read]);

	if (located.choosing && page.error === null) {
		return (
			<Page ctx={ctx} crumbs={questionCrumbs(questionKey, null)} title="Q&A">
				<LocatedChoice ctx={ctx} kind="question" matches={located.matches} />
			</Page>
		);
	}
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
