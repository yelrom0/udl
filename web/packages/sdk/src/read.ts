/**
 * The blocks udl's answers are read with (45.48, 45.49), on Zod. Reading is lenient: a field that is
 * missing, or is something else than it should be, becomes an empty one, and a field the page
 * doesn't know is left out. So a page never goes blank because udl is newer or older than it is.
 *
 * Nothing here refuses a value: `parse` always answers. A shape's type is `Read<typeof …>`.
 */

import * as z from "zod/mini";
import type { JsonObject, JsonValue } from "./index";

// (udl's page rules allow no generated code. Zod's full package tries it to read objects faster;
// `zod/mini` doesn't, and this keeps it so.)
z.config({ jitless: true });

/** What a schema reads. */
export type Read<Schema extends z.core.$ZodType> = z.output<Schema>;

/** What a schema reads, read-only all the way down. JSON that is kept as it came stays as it is:
 * it is another reader's. */
export type Answer<Schema extends z.core.$ZodType> = Still<z.output<Schema>>;
type Still<Value> = JsonValue extends Value
	? Value
	: Value extends readonly (infer One)[]
		? readonly Still<One>[]
		: Value extends object
			? { readonly [Name in keyof Value]: Still<Value[Name]> }
			: Value;

/** `Value`, where one that isn't read from udl (a page makes it, or a test) may leave `Names` out. */
export type MayOmit<Value, Names extends keyof Value> = Omit<Value, Names> &
	Partial<Pick<Value, Names>>;

const isObject = (value: unknown): value is Record<string, unknown> =>
	typeof value === "object" && value !== null && !Array.isArray(value);

/** Text, or `fallback` for anything else. */
export const textOr = (fallback: string) => z.catch(z.string(), fallback);

/** Text, or an empty one. */
export const text = textOr("");

/** Text (an empty one too), or null. */
export const textOrNull = z.catch(z.nullable(z.string()), null);

/** Text that says something, or null: an empty one is null as well. */
export const filled = z.catch(z.nullable(z.string().check(z.minLength(1))), null);

/** Text, or nothing: for a field that is only there when it was sent. */
export const textIfSent = z.catch(z.optional(z.string()), undefined);

/** A number, or 0. */
export const number = z.catch(z.number(), 0);

/** A number, or null where an older udl didn't send one. */
export const count = z.catch(z.nullable(z.number()), null);

/** A number that udl sends as text (a `Decimal`: `"0.42"`) or as a number, or null. */
export const decimal = z.pipe(
	z.transform((value: unknown) => {
		const read = typeof value === "string" && value.trim() !== "" ? Number(value) : value;
		return typeof read === "number" && Number.isFinite(read) ? read : null;
	}),
	z.nullable(z.number()),
);

/** On only when it is true. */
export const flag = z.catch(z.boolean(), false);

/** On, unless it was sent as something else than true: an older udl doesn't send it. */
export const onUnlessSent = z.catch(z._default(z.boolean(), true), false);

/** On, unless it is false. */
export const onUnlessOff = z.catch(z.boolean(), true);

/** On, off, or null when udl doesn't know. */
export const yesNoOrNull = z.catch(z.nullable(z.boolean()), null);

/** One of a few words, or null. */
export const oneOf = <const Words extends readonly string[]>(words: Words) =>
	z.catch(z.nullable(z.enum(words)), null);

/** One of a few words, or `fallback`, which is one of them. */
export const wordOr = <const Words extends readonly string[]>(
	words: Words,
	fallback: NoInfer<Words[number]>,
) => z.catch(z.enum(words), fallback);

/** An object, kept as it came, or an empty one. */
export const jsonObject = z.catch(z.custom<JsonObject>(isObject), () => ({}));

/** JSON, kept as it came (null when nothing was sent): what it holds is another reader's. */
export const anyJson = z.pipe(
	z.transform((value: unknown) => value ?? null),
	z.custom<JsonValue>(() => true),
);

/** JSON, kept as it came, or nothing: for a field that is only there when it was sent. */
export const jsonIfSent = z.optional(z.custom<JsonValue>(() => true));

/** A list of what `one` reads, or an empty one. */
export const list = <One extends z.core.$ZodType>(one: One) => {
	const all = z.array(one);
	return z.transform((value: unknown): readonly z.output<One>[] =>
		Array.isArray(value) ? z.parse(all, value) : [],
	);
};

/** A list of what `one` reads, without the items that it reads as null, or an empty one. */
export const some = <One extends z.core.$ZodType>(one: One) => {
	const all = list(one);
	return z.transform((value: unknown): readonly NonNullable<z.output<One>>[] =>
		z.parse(all, value).filter((read) => read !== null && read !== undefined),
	);
};

/** The texts of a list; anything else in it is left out. */
export const onlyTexts = z.pipe(
	z.transform((value: unknown) =>
		Array.isArray(value) ? value.filter((one) => typeof one === "string") : [],
	),
	z.array(z.string()),
);

// (Read-only is a matter of the types here: Zod's own `readonly` freezes what it read.)
const objectOf = (value: unknown): Record<string, unknown> => (isObject(value) ? value : {});

/** An object by its keys, each of them as `one` reads it. */
export const record = <One extends z.core.$ZodType>(one: One) => {
	const all = z.record(z.string(), one);
	return z.transform(
		(value: unknown): Readonly<z.output<typeof all>> => z.parse(all, objectOf(value)),
	);
};

/** An object by its keys, without the ones that `one` reads as null, or an empty one. */
export const someByKey = <One extends z.core.$ZodType>(one: One) =>
	z.transform((value: unknown): Readonly<Record<string, NonNullable<z.output<One>>>> => {
		const found: Record<string, NonNullable<z.output<One>>> = {};
		for (const [key, item] of Object.entries(objectOf(value))) {
			const read = z.parse(one, item);
			if (read !== null && read !== undefined) {
				found[key] = read;
			}
		}
		return found;
	});

/** An object with these fields, each of them always there. */
export const shape = <Fields extends z.core.$ZodLooseShape>(fields: Fields) => {
	const all = z.object(fields);
	return z.transform(
		(value: unknown): Readonly<z.output<typeof all>> => z.parse(all, objectOf(value)),
	);
};

/** What `one` reads, or null when there is nothing to read. */
export const orNull = <One extends z.core.$ZodType>(one: One) =>
	z.transform((value: unknown): z.output<One> | null =>
		value === undefined || value === null ? null : z.parse(one, value),
	);

/** What `one` reads of an object, or null for anything else. */
export const objectOrNull = <One extends z.core.$ZodType>(one: One) =>
	z.transform((value: unknown): z.output<One> | null =>
		isObject(value) ? z.parse(one, value) : null,
	);

/** What `make` makes of what `one` reads: for an answer whose fields the page joins or renames. */
export const made = <One extends z.core.$ZodType, Made>(
	one: One,
	make: (read: z.output<One>) => Made,
) => z.transform((value: unknown): Readonly<Made> => make(z.parse(one, value)));

/** What `one` reads of the JSON this browser keeps, or null when there is none to read. */
export function stored<One extends z.core.$ZodType>(
	kept: string | null,
	one: One,
): z.output<One> | null {
	if (kept === null) {
		return null;
	}
	try {
		return z.parse(one, JSON.parse(kept));
	} catch {
		return null;
	}
}
