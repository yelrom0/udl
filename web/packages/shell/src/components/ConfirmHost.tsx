/**
 * The page's questions (`ctx.confirm`): one at a time, in daisyUI's modal, answered with the
 * buttons the caller named.
 */

import { answer, useQuestion } from "../stores/confirms";
import { ConfirmDialog } from "./ConfirmDialog";
import { ConfirmItHost } from "./ConfirmItDialog";

export function ConfirmHost() {
	const question = useQuestion();
	return (
		<>
			{question === null ? null : (
				<ConfirmDialog
					open
					title="Are you sure?"
					message={question.question}
					confirmLabel={question.ok}
					cancelLabel={question.cancel}
					onConfirm={() => {
						answer(true);
					}}
					onCancel={() => {
						answer(false);
					}}
				/>
			)}
			<ConfirmItHost />
		</>
	);
}
