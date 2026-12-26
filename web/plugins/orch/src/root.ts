/** Find an element by id in the root the page is drawn in: a plugin's page lives in a shadow
 * root, where `document.getElementById` does not see it (45.20). */
export function findInRoot(container: HTMLElement | null, id: string): HTMLElement | null {
	if (container === null) {
		return null;
	}
	const root = container.getRootNode();
	if (root instanceof Document || root instanceof ShadowRoot) {
		return root.getElementById(id);
	}
	return null;
}
