import type { JsonValue, UIContext } from "@udl/ui-sdk";
import { list, onlyTexts, shape, text } from "@udl/ui-sdk/read";
import { createStore } from "zustand/vanilla";
import { isRefusal, messageOf } from "../json";
import {
	type Estimate,
	estimateOf,
	type Readiness,
	readinessOf,
	sessionOfTask,
	type TaskInfo,
	type TaskSession,
	taskInfoOf,
} from "../model";
import type { Loaded } from "./inbox";
import { coalesced, onChanges, orNone } from "./once";

/** What a task's page holds: the task, what it takes, whether its pull may merge, and its
 * session. */
export interface TaskState {
	readonly info: TaskInfo | null;
	readonly estimate: Estimate | null;
	readonly readiness: Readiness | null;
	readonly session: TaskSession | null;
	/** Every agent's name: an assignee that is one of them is a page to go to. */
	readonly agents: readonly string[];
	readonly error: string | null;
	readonly refused: boolean;
}

/**
 * What changes a task's page: its state (a move), its pull's checks and the bot's review, a
 * note, a question asked or answered, and a session starting or ending (its link).
 */
const KINDS: readonly string[] = [
	"orch_project",
	"orch_feature",
	"orch_task",
	"orch_link",
	"orch_action",
	"orch_question",
	"orch_message",
	"orch_note",
	"orch_agent",
	"orch_agent_session",
	"orch_state_change",
	"orch_wait",
	"orch_review",
	"orch_gate_job",
	"orch_host_issue",
	"orch_model_outage",
	"orch_usage_alert",
];

/** A task's page (29.5), read when the store is made and again when any of the above moves. */
export function taskStore(ctx: UIContext, key: string, start?: TaskState): Loaded<TaskState> {
	const store = createStore<TaskState>(
		() =>
			start ?? {
				info: null,
				estimate: null,
				readiness: null,
				session: null,
				agents: [],
				error: null,
				refused: false,
			},
	);
	let stopped = false;
	let knownProject = "";
	const reads = coalesced(
		async () => {
			const info = await ctx.call("orch_get_task", { key });
			// (The project is the feature's own answer: `orch_estimate` names it.)
			const project = TaskAnswer.parse(info).feature.project;
			// (Each of these is beside the task, not the task: one udl cannot answer — no GitHub
			// account is connected, say — leaves its own card unsaid, and the page stands.)
			const [estimate, readiness, agents, tasks] = await Promise.all([
				orNone(ctx.call("orch_estimate", { project, task: key })),
				orNone(ctx.call("orch_readiness", { key, project })),
				orNone(ctx.call("orch_list_agents", {})),
				// (The project's tasks, not its feature's: what a task unblocks may be in another
				// feature, and `needs` names a key of the project.)
				orNone(ctx.call("orch_list_tasks", { project, brief: true })),
			]);
			if (!stopped) {
				knownProject = project;
				store.setState({
					info: taskInfoOf(info, unblocksOf(tasks, key)),
					estimate: estimate === undefined ? null : estimateOf(estimate),
					readiness: readiness === undefined ? null : readinessOf(readiness),
					session: sessionOfTask(agents, key),
					agents: AgentNames.parse(agents).items.map((one) => one.agent.name),
					error: null,
					refused: false,
				});
			}
		},
		(error) => {
			if (!stopped) {
				store.setState((was) =>
					isRefusal(error)
						? {
								info: null,
								estimate: null,
								readiness: null,
								session: null,
								agents: [],
								error: messageOf(error),
								refused: true,
							}
						: { ...was, error: messageOf(error) },
				);
			}
		},
		true,
	);
	const unsubscribe = onChanges(
		ctx,
		KINDS,
		() => knownProject,
		() => {
			void reads.ask();
		},
	);
	void reads.ask();
	return {
		store,
		refresh: () => reads.ask(),
		stop: () => {
			stopped = true;
			reads.stop();
			unsubscribe();
		},
	};
}

/** The task's own answer, as far as asking for the rest needs it. */
const TaskAnswer = shape({ feature: shape({ project: text }) });

/** Every agent's name, as `orch_list_agents` sends them. */
const AgentNames = shape({ items: list(shape({ agent: shape({ name: text }) })) });

/** What each of a project's tasks waits for, as `orch_list_tasks` answers it. */
const Needs = shape({ tasks: list(shape({ key: text, needs: onlyTexts })) });

/** The keys of the tasks whose `needs` name `key` (in the order udl lists them). */
function unblocksOf(tasks: JsonValue | undefined, key: string): string[] {
	return Needs.parse(tasks)
		.tasks.filter((task) => task.needs.includes(key))
		.map((task) => task.key);
}
