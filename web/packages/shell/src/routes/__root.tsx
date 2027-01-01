/**
 * The page's frame: a daisyUI drawer (the nav, on a phone too) around a navbar (the live
 * connection, the theme, the panels, signing out) and the route's own page, with the open
 * panels beside it (29.12). It also decides whether there is a page to show: udl answers a
 * request without its key only with a session, so a page that is not signed in goes to the
 * login page.
 *
 * A panel popped out is a window of its own (`/panel/<plugin>/<id>`): it is the panel, and no
 * frame at all.
 */

import {
	createRootRoute,
	Link,
	Outlet,
	redirect,
	useLocation,
	useNavigate,
	useRouter,
} from "@tanstack/react-router";
import { Icon } from "@udl/ui";
import { useEffect, useRef, useState } from "react";
import { ConfirmHost } from "../components/ConfirmHost";
import { HeaderPoint } from "../components/HeaderPoint";
import { Logo } from "../components/Logo";
import { Menu } from "../components/Menu";
import { PanelButtons, PanelHost } from "../components/PanelHost";
import { SettingsNav } from "../components/SettingsNav";
import { ShellBreadcrumbs } from "../components/ShellBreadcrumbs";
import { ThemeSwitcher } from "../components/ThemeSwitcher";
import { WorkspaceMenu } from "../components/WorkspaceMenu";
import { loadGeneratedAfterSignIn, needsGeneratedRetry } from "../generated/load";
import { WIDE_QUERY } from "../layout";
import { startLive } from "../live/connection";
import {
	ACCOUNT_PAGE,
	isSettingsPath,
	mayReadArea,
	pageRule,
	settingsPages,
	visiblePages,
} from "../people/nav";
import {
	forgetAuthorizeRequest,
	forgetDeviceLink,
	rememberAuthorizeRequest,
	rememberDeviceLink,
	usePeople,
} from "../people/store";
import { shellTrail } from "../plugins/trails";
import { BASE } from "../router";
import { useLive } from "../stores/live";
import { useNav, usePlugins } from "../stores/plugins";
import { preferences, usePreferences } from "../stores/preferences";
import { check, session, signOut, useSession } from "../stores/session";
import { applyTheme, useTheme } from "../stores/theme";
import { clearVisited, recordVisit } from "../stores/visited";
import { basePath } from "../workspace";

export const Route = createRootRoute({
	beforeLoad: async ({ location }) => {
		// (Asked once a visit: the store keeps the answer, and signing in or out sets it.)
		const known = session.getState().state;
		const state = known === "unknown" ? await check() : known;
		if (state === "signed-in") {
			await Promise.all([usePeople.getState().identify(), preferences.getState().load()]);
			if (needsGeneratedRetry()) {
				await loadGeneratedAfterSignIn();
			}
		} else {
			usePeople.getState().resetViewer();
			preferences.getState().clear();
			await usePeople.getState().loadMethods();
		}
		const withoutBase = location.pathname.startsWith(BASE)
			? location.pathname.slice(BASE.length)
			: location.pathname;
		const path = withoutBase.replace(/^\/ui(?=\/)/, "") || "/";
		const hash = window.location.hash.replace(/^#/, "");
		if (
			(path === "/authorize" || path === "/device" || path === "/another-device") &&
			hash !== ""
		) {
			window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}`);
			if (path === "/authorize") {
				try {
					rememberAuthorizeRequest(decodeURIComponent(hash));
				} catch {
					forgetAuthorizeRequest();
				}
			}
			if (path === "/another-device") {
				if (state === "signed-in") {
					try {
						rememberDeviceLink(decodeURIComponent(hash));
					} catch {
						forgetDeviceLink();
					}
				} else {
					forgetDeviceLink();
				}
			}
		}
		if (
			state === "signed-out" &&
			path !== "/login" &&
			path !== "/pair" &&
			path !== "/invite" &&
			path !== "/reset" &&
			path !== "/another-device"
		) {
			if (path === "/authorize" || path === "/device") {
				const next = `/ui${location.pathname}${location.searchStr}`;
				throw redirect({ to: "/login", search: { next } });
			}
			throw redirect({ to: "/login" });
		}
	},
	component: Layout,
});

function ThemeAndSignOut({ onSignOut }: { readonly onSignOut: () => void }) {
	return (
		<>
			<ThemeSwitcher />
			<button
				type="button"
				className="btn btn-ghost btn-sm btn-square"
				aria-label="Sign out"
				title="Sign out"
				onClick={onSignOut}
			>
				<Icon name="log-out" className="size-4" />
			</button>
		</>
	);
}

function useWide(): boolean {
	const [wide, setWide] = useState(() => window.matchMedia(WIDE_QUERY).matches);
	useEffect(() => {
		const media = window.matchMedia(WIDE_QUERY);
		const update = () => setWide(media.matches);
		update();
		media.addEventListener("change", update);
		return () => {
			media.removeEventListener("change", update);
		};
	}, []);
	return wide;
}

function Layout() {
	const navigate = useNavigate();
	const router = useRouter();
	const state = useSession();
	const theme = useTheme();
	const connection = useLive((live) => live.connection);
	const viewer = usePeople((people) => people.viewer);
	const identifyError = usePeople((people) => people.identifyError);
	const hubAdmin = usePeople((people) => people.hubAdmin);
	const reads = usePeople((people) => people.reads);
	const manages = usePeople((people) => people.manages);
	const preferenceError = usePreferences((state) => state.error);
	const manifests = usePlugins();
	const wide = useWide();
	const nav = useRef<HTMLInputElement>(null);
	const location = useLocation();
	const at = location.pathname;
	const path = at.replace(/^\/ui(?=\/)/, "") || "/";
	// (The shell's own pages and each plugin's: one list, from 18.9's registry.)
	const pages = useNav();
	// (32.7: a person sees the pages whose area they have a read permission for; the owner's
	// key and a hub admin see all of them.)
	const isPerson = viewer === "person";
	const rule = pageRule(path, pages, manifests);
	const mayRead = mayReadArea(rule.area, reads, hubAdmin, isPerson, rule.needs, manages);
	const shownPages = visiblePages(pages, reads, hubAdmin, isPerson, manages);
	const settings = settingsPages(shownPages);
	const onSettings = isSettingsPath(path, [...pages, ACCOUNT_PAGE]);
	const canReadEvents = mayReadArea("events", reads, hubAdmin, isPerson);
	const signOutNow = () => {
		clearVisited();
		void signOut().then(() => navigate({ to: "/login" }));
	};

	useEffect(() => {
		if (state !== "signed-in") {
			return;
		}
		const clean = path.length > 1 ? path.replace(/\/+$/, "") : path;
		// (The authorization page carries a request in its address; it is never kept.)
		if (clean === "/authorize" || clean.startsWith("/authorize/")) {
			return;
		}
		const trail = shellTrail(clean);
		// (The router's location is under its base path; the trail keeps the browser's own address,
		// with its workspace, so a crumb's last address is one the server can answer.)
		const search = location.searchStr ?? "";
		const hash = location.hash === "" ? "" : `#${location.hash}`;
		recordVisit({
			path: clean,
			address: `${basePath()}${location.pathname}${search}${hash}`,
			title: trail?.title ?? "",
		});
	}, [state, path, location.searchStr, location.hash, location.pathname]);

	useEffect(() => {
		applyTheme(theme);
	}, [theme]);

	useEffect(() => {
		if (
			state === "signed-out" &&
			path !== "/pair" &&
			path !== "/login" &&
			path !== "/invite" &&
			path !== "/reset" &&
			path !== "/another-device"
		) {
			if (path === "/authorize" || path === "/device") {
				const next = `${window.location.pathname}${window.location.search}`;
				void navigate({ to: "/login", search: { next } });
				return;
			}
			void navigate({ to: "/login" });
		}
	}, [state, path, navigate]);

	// (Live data only while the page may read it: udl's streams are the API's, behind the session.
	// Without events.read the stream is not opened at all, and lists are loaded again when the
	// page comes back into view.)
	useEffect(() => {
		if (state !== "signed-in" || viewer === "unknown") {
			return;
		}
		if (!canReadEvents) {
			const refresh = () => {
				if (document.visibilityState === "visible") {
					void router.invalidate();
				}
			};
			document.addEventListener("visibilitychange", refresh);
			return () => {
				document.removeEventListener("visibilitychange", refresh);
			};
		}
		const live = startLive({ reload: () => void router.invalidate() });
		return live.stop;
	}, [state, viewer, canReadEvents, router]);

	// (The login page, or the page udl said to show before signing in: `beforeLoad` asked.)
	if (state !== "signed-in") {
		return <Outlet />;
	}

	// (Signed in but who they are could not be checked: no page, nav or live data yet.)
	if (viewer === "unknown") {
		return (
			<div className="flex min-h-screen items-center justify-center p-4">
				<div className="card w-full max-w-sm bg-base-200 p-6 shadow">
					<h1 className="card-title text-2xl">
						<Logo />
					</h1>
					{identifyError === null ? (
						<output className="mt-3">Checking your account…</output>
					) : (
						<>
							<p role="alert" className="mt-3 text-error">
								{identifyError}
							</p>
							<button
								type="button"
								className="btn btn-primary mt-4"
								onClick={() => {
									void usePeople.getState().identify();
								}}
							>
								Try again
							</button>
						</>
					)}
				</div>
			</div>
		);
	}

	// (A panel's own window is the panel, and nothing else.)
	if (at.startsWith("/panel/")) {
		return <Outlet />;
	}

	// (OAuth's consent and device pages, and approving another browser's sign-in, are standalone
	// like the login page: any person may allow a program or another device.)
	if (path === "/authorize" || path === "/device" || path === "/another-device") {
		return <Outlet />;
	}

	return (
		<div className="flex min-h-dvh flex-col">
			<a
				href="#main"
				className="sr-only focus:not-sr-only focus:fixed focus:left-2 focus:top-2 focus:z-50 focus:btn focus:btn-sm"
			>
				Skip to the page
			</a>
			<header className="udl-header navbar sticky top-0 z-40 flex-nowrap items-center gap-0 bg-base-200 p-0">
				<div className="flex h-full flex-none items-center lg:w-56">
					<div className="flex-none lg:hidden">
						{/* (daisyUI's drawer is a checkbox; the button is what a keyboard and a screen
						    reader can use.) */}
						<button
							type="button"
							className="btn btn-square btn-ghost"
							aria-label="Menu"
							onClick={() => {
								if (nav.current !== null) {
									nav.current.checked = !nav.current.checked;
								}
							}}
						>
							<Icon name="menu" className="size-5" />
						</button>
					</div>
					<Link to="/" aria-label="udl" className="btn btn-ghost px-2 text-xl">
						<Logo className="h-5 w-auto" />
					</Link>
					{wide && <WorkspaceMenu />}
				</div>
				<div className="flex h-full min-w-0 flex-1 items-center gap-(--udl-header-gap) whitespace-nowrap px-1 sm:px-2">
					{wide ? <HeaderPoint place="start" /> : null}
					<div className="ml-auto flex h-full min-w-0 items-center gap-(--udl-header-gap)">
						<span
							data-testid="live-dot"
							className="inline-flex h-8 min-w-8 items-center justify-center gap-1 max-[359px]:min-w-7"
							title={connection}
						>
							<span
								className={`inline-block size-2 rounded-full ${connection === "live" ? "bg-success" : "bg-base-content/30"}`}
								aria-hidden="true"
							/>
							<span className={connection === "live" ? "sr-only" : undefined}>{connection}</span>
						</span>
						<HeaderPoint />
						<PanelButtons />
						{wide ? <ThemeAndSignOut onSignOut={signOutNow} /> : null}
					</div>
				</div>
			</header>
			<div className="drawer min-h-0 flex-1 lg:drawer-open">
				<input ref={nav} id="nav" type="checkbox" className="drawer-toggle" />
				<div className="drawer-side z-10">
					<label htmlFor="nav" className="drawer-overlay" aria-label="Close the menu" />
					<div className="flex h-full w-56 flex-col bg-base-200">
						{!wide && <WorkspaceMenu className="w-full border-b border-base-300 p-2" />}
						{!wide ? (
							<aside className="udl-header-start w-full border-b border-base-300 p-2">
								<HeaderPoint place="start" />
							</aside>
						) : null}
						<div className="min-h-0 flex-1">
							<Menu
								pages={shownPages}
								path={path}
								settingsActive={onSettings}
								onNavigate={() => {
									// (On a phone the nav covers the page: choosing a page closes it.)
									if (nav.current !== null) {
										nav.current.checked = false;
									}
								}}
								footer={
									wide ? undefined : (
										<div className="flex items-center justify-between gap-2 border-t border-base-300 p-2">
											<ThemeAndSignOut onSignOut={signOutNow} />
										</div>
									)
								}
							/>
						</div>
					</div>
				</div>
				<div className="drawer-content flex min-h-0 flex-col">
					{preferenceError === null ? null : (
						<div role="alert" className="alert alert-error m-2">
							<span>{preferenceError}</span>
							<button
								type="button"
								className="btn btn-sm btn-ghost"
								onClick={() => preferences.getState().clearError()}
							>
								Dismiss
							</button>
						</div>
					)}
					<div className="flex min-h-0 flex-1 flex-col lg:flex-row">
						{onSettings && settings.length > 0 && <SettingsNav pages={shownPages} />}
						<div className="flex min-h-0 flex-1">
							<main id="main" tabIndex={-1} className="min-w-0 flex-1 p-4 lg:p-8">
								{mayRead ? (
									<>
										<ShellBreadcrumbs path={path} />
										<Outlet />
									</>
								) : (
									<p className="my-6">Your role doesn't include this page.</p>
								)}
							</main>
							<PanelHost />
						</div>
					</div>
					<ConfirmHost />
				</div>
			</div>
		</div>
	);
}
