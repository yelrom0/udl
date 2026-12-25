/**
 * The browser's passkey calls (32.4): turn udl's JSON options into WebAuthn options, ask the
 * authenticator, and send back the credential's JSON. A person cancelling the browser prompt is
 * a normal outcome, not an error.
 */

export type PasskeyResult =
	| { readonly kind: "ok"; readonly credential: unknown }
	| { readonly kind: "cancelled" }
	| { readonly kind: "unsupported" };

export function passkeysSupported(): boolean {
	return (
		typeof window !== "undefined" &&
		typeof window.PublicKeyCredential !== "undefined" &&
		typeof navigator !== "undefined" &&
		typeof navigator.credentials !== "undefined" &&
		typeof navigator.credentials.create === "function" &&
		typeof navigator.credentials.get === "function"
	);
}

function errorName(error: unknown): string {
	if (
		typeof error === "object" &&
		error !== null &&
		"name" in error &&
		typeof error.name === "string"
	) {
		return error.name;
	}
	return "";
}

function credentialJson(credential: Credential): unknown {
	if (credential instanceof PublicKeyCredential) {
		return credential.toJSON();
	}
	return credential;
}

export async function createPasskey(
	options: unknown,
	{ securityKey = false }: { readonly securityKey?: boolean } = {},
): Promise<PasskeyResult> {
	if (!passkeysSupported()) {
		return { kind: "unsupported" };
	}
	const statics = window.PublicKeyCredential;
	if (typeof statics.parseCreationOptionsFromJSON !== "function") {
		return { kind: "unsupported" };
	}
	type Selection = AuthenticatorSelectionCriteria & { authenticatorAttachment?: string };
	type CreationWithHints = Omit<PublicKeyCredentialCreationOptions, "authenticatorSelection"> & {
		hints?: readonly string[];
		authenticatorSelection?: Selection;
	};
	let parsed: CreationWithHints;
	try {
		parsed = statics.parseCreationOptionsFromJSON(
			options as PublicKeyCredentialCreationOptionsJSON,
		);
	} catch {
		throw new Error("udl sent passkey options this browser could not read.");
	}
	if (securityKey) {
		parsed = {
			...parsed,
			hints: ["security-key"],
			authenticatorSelection: {
				...parsed.authenticatorSelection,
				authenticatorAttachment: "cross-platform",
			},
		};
	}
	try {
		const credential = await navigator.credentials.create({ publicKey: parsed });
		if (credential === null) {
			return { kind: "cancelled" };
		}
		return { kind: "ok", credential: credentialJson(credential) };
	} catch (error) {
		const name = errorName(error);
		if (name === "NotAllowedError" || name === "AbortError") {
			return { kind: "cancelled" };
		}
		if (name === "NotSupportedError") {
			return { kind: "unsupported" };
		}
		if (name === "InvalidStateError") {
			throw new Error(
				"This device already has a passkey here. Use it to sign in, or remove it first.",
			);
		}
		throw error;
	}
}

export async function getPasskey(options: unknown): Promise<PasskeyResult> {
	if (!passkeysSupported()) {
		return { kind: "unsupported" };
	}
	const statics = window.PublicKeyCredential;
	if (typeof statics.parseRequestOptionsFromJSON !== "function") {
		return { kind: "unsupported" };
	}
	let parsed: PublicKeyCredentialRequestOptions;
	try {
		parsed = statics.parseRequestOptionsFromJSON(options as PublicKeyCredentialRequestOptionsJSON);
	} catch {
		throw new Error("udl sent passkey options this browser could not read.");
	}
	try {
		const credential = await navigator.credentials.get({ publicKey: parsed });
		if (credential === null) {
			return { kind: "cancelled" };
		}
		return { kind: "ok", credential: credentialJson(credential) };
	} catch (error) {
		const name = errorName(error);
		if (name === "NotAllowedError" || name === "AbortError") {
			return { kind: "cancelled" };
		}
		if (name === "NotSupportedError") {
			return { kind: "unsupported" };
		}
		throw error;
	}
}
