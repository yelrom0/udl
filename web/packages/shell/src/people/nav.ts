import type { NavEntry } from "../plugins/registry";
import { UDL } from "../plugins/own";

/** The account page's own nav entry (32.4): shown to people, never to the hub's API key. */
export const ACCOUNT_PAGE: NavEntry = { plugin: UDL, title: "Account", to: "/account" };
