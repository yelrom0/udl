import { afterEach, describe, expect, it, vi } from "vitest";
import { createPasskey, getPasskey, passkeysSupported } from "./webauthn";

const originalCredentials = navigator.credentials;

function stubCredentials(value: unknown): void {
	Object.defineProperty(navigator, "credentials", { value, configurable: true });
}

afterEach(() => {
	vi.unstubAllGlobals();
	Object.defineProperty(navigator, "credentials", {
		value: originalCredentials,
		configurable: true,
	});
});

describe("passkey support", () => {
	it("needs a browser with both create and get", () => {
		vi.stubGlobal("PublicKeyCredential", undefined);
		expect(passkeysSupported()).toBe(false);

		vi.stubGlobal("PublicKeyCredential", {});
		stubCredentials(undefined);
		expect(passkeysSupported()).toBe(false);

		stubCredentials({ create: () => undefined });
		expect(passkeysSupported()).toBe(false);

		stubCredentials({ create: () => undefined, get: () => undefined });
		expect(passkeysSupported()).toBe(true);
	});

	it("reports unsupported when the browser has no passkeys or parser", async () => {
		vi.stubGlobal("PublicKeyCredential", undefined);
		expect(await createPasskey({})).toEqual({ kind: "unsupported" });
		expect(await getPasskey({})).toEqual({ kind: "unsupported" });

		vi.stubGlobal("PublicKeyCredential", {});
		stubCredentials({ create: () => undefined, get: () => undefined });
		expect(await createPasskey({})).toEqual({ kind: "unsupported" });
		expect(await getPasskey({})).toEqual({ kind: "unsupported" });
	});
});

describe("creating a passkey", () => {
	function statics(parse: (value: unknown) => unknown = (value) => value): void {
		class FakePublicKeyCredential {
			static parseCreationOptionsFromJSON = parse;
			static parseRequestOptionsFromJSON = parse;

			toJSON() {
				return { id: "fake", type: "public-key" };
			}
		}
		vi.stubGlobal("PublicKeyCredential", FakePublicKeyCredential);
	}

	it("rejects options the browser could not read", async () => {
		statics(() => {
			throw new Error("bad");
		});
		stubCredentials({ create: vi.fn(), get: vi.fn() });
		await expect(createPasskey({})).rejects.toThrow("could not read");
		await expect(getPasskey({})).rejects.toThrow("could not read");
	});

	it("treats a null credential or a cancelled prompt as cancelled", async () => {
		statics();
		stubCredentials({ create: vi.fn(async () => null), get: vi.fn(async () => null) });
		expect(await createPasskey({})).toEqual({ kind: "cancelled" });
		expect(await getPasskey({})).toEqual({ kind: "cancelled" });

		for (const name of ["NotAllowedError", "AbortError"]) {
			const fail = vi.fn(async () => {
				throw Object.assign(new Error("no"), { name });
			});
			stubCredentials({ create: fail, get: fail });
			expect(await createPasskey({})).toEqual({ kind: "cancelled" });
			expect(await getPasskey({})).toEqual({ kind: "cancelled" });
		}

		const unsupported = vi.fn(async () => {
			throw Object.assign(new Error("no"), { name: "NotSupportedError" });
		});
		stubCredentials({ create: unsupported, get: unsupported });
		expect(await createPasskey({})).toEqual({ kind: "unsupported" });
		expect(await getPasskey({})).toEqual({ kind: "unsupported" });
	});

	it("asks for a cross-platform security key when asked", async () => {
		statics();
		const create = vi.fn(async (_options: unknown) => null);
		stubCredentials({ create, get: vi.fn() });
		await createPasskey(
			{
				challenge: "x",
				authenticatorSelection: { userVerification: "required", residentKey: "preferred" },
			},
			{ securityKey: true },
		);
		const sent = create.mock.calls[0]?.[0] as {
			readonly publicKey: {
				readonly hints?: readonly string[];
				readonly authenticatorSelection?: {
					readonly authenticatorAttachment?: string;
					readonly userVerification?: string;
					readonly residentKey?: string;
				};
			};
		};
		expect(sent.publicKey.hints).toEqual(["security-key"]);
		expect(sent.publicKey.authenticatorSelection).toEqual({
			authenticatorAttachment: "cross-platform",
			userVerification: "required",
			residentKey: "preferred",
		});
	});

	it("says this device already has a passkey when creation says InvalidStateError", async () => {
		statics();
		const fail = vi.fn(async () => {
			throw Object.assign(new Error("already"), { name: "InvalidStateError" });
		});
		stubCredentials({ create: fail, get: vi.fn() });
		await expect(createPasskey({})).rejects.toThrow("already has a passkey");
	});

	it("throws other failures as they are, whatever their shape", async () => {
		statics();
		for (const thrown of [new Error("odd"), "a string", { name: 42 }, null]) {
			const fail = vi.fn(async () => {
				throw thrown;
			});
			stubCredentials({ create: fail, get: fail });
			await expect(createPasskey({})).rejects.toBe(thrown);
			await expect(getPasskey({})).rejects.toBe(thrown);
		}
	});

	it("returns a credential's JSON when it is a public-key credential, and the credential otherwise", async () => {
		statics();
		const plain = { id: "plain" };
		stubCredentials({ create: vi.fn(async () => plain), get: vi.fn(async () => plain) });
		expect(await createPasskey({})).toEqual({ kind: "ok", credential: plain });
		expect(await getPasskey({})).toEqual({ kind: "ok", credential: plain });

		class WithJson {
			static parseCreationOptionsFromJSON = (value: unknown) => value;
			static parseRequestOptionsFromJSON = (value: unknown) => value;

			toJSON() {
				return { id: "json" };
			}
		}
		vi.stubGlobal("PublicKeyCredential", WithJson);
		const withJson = new WithJson();
		stubCredentials({ create: vi.fn(async () => withJson), get: vi.fn(async () => withJson) });
		expect(await createPasskey({})).toEqual({ kind: "ok", credential: { id: "json" } });
		expect(await getPasskey({})).toEqual({ kind: "ok", credential: { id: "json" } });
	});
});
