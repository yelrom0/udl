/** A model's name, as a link to its page on the AI page (20.12). */

import { workspaceHref } from "./workspace";

/** A model's provider and its name within that provider: a model id's first part is its
 * provider, and a bare name has none. */
export function modelParts(model: string, provider = ""): { provider: string; name: string } {
	if (provider !== "") {
		const prefix = `${provider}/`;
		return { provider, name: model.startsWith(prefix) ? model.slice(prefix.length) : model };
	}
	const at = model.indexOf("/");
	if (at > 0) {
		return { provider: model.slice(0, at), name: model.slice(at + 1) };
	}
	return { provider: "", name: model };
}

/** Where a model's own page is: under `/ui`, in the open workspace, each part of the name
 * encoded for itself (never `%2F`). */
export function modelHref(model: string, provider = ""): string {
	const parts = modelParts(model, provider);
	const first = parts.provider === "" ? "-" : parts.provider;
	const name = parts.name.split("/").map(encodeURIComponent).join("/");
	return workspaceHref(`/ui/ai/models/${encodeURIComponent(first)}/${name}`);
}

export interface ModelLinkProps {
	/** The model as udl names it (`openrouter/deepseek/x` or `deepseek/x`). */
	readonly model: string;
	/** Its provider, when the model is the provider's own name (`deepseek/x`). */
	readonly provider?: string;
	/** What to show (the model by default). */
	readonly label?: string;
}

/** A model's name that leads to what it has worked on. */
export function ModelLink({ model, provider = "", label }: ModelLinkProps) {
	if (model === "") {
		return null;
	}
	return (
		<a className="link font-mono" href={modelHref(model, provider)}>
			{label ?? model}
		</a>
	);
}
