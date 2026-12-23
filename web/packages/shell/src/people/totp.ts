/**
 * The otpauth address an authenticator app reads from the QR code (32.4). The server hands the
 * browser a bare base32 secret for a new invitation or a replacement second factor; the browser
 * puts it in this address once the person has typed their handle.
 */
export function totpAddress(handle: string, secret: string): string {
	const name = handle.trim();
	return `otpauth://totp/udl:${encodeURIComponent(name)}?secret=${encodeURIComponent(secret)}&issuer=udl`;
}
