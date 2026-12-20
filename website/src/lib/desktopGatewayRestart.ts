/**
 * The desktop app's own restart of the gateway it runs, in one place: whether the
 * app runs the gateway this page shows, and the restart through it.
 *
 * `window.gatewayRestartAPI` is the bridge the app's preload exposes
 * (electron/preload.js). The app restarts its gateway by stopping it and starting
 * a new process (electron/runtime/gateway/user-restart.js), never with the
 * gateway's own `POST /api/restart`, which execs in place: same pid, and a restart
 * the app's supervisor cannot follow. `api.restartGateway` and Settings → About's
 * row (`DesktopGatewayRestartRow`) both restart through here.
 */
import { ApiError } from '../api/apiError'
import { i18nT } from '../i18n/t'

/** Whether the desktop app runs the gateway this page shows: true only in the
 *  app's main window, on a gateway the app spawned and still runs. A plain
 *  browser, a window on a remote crew, a gateway the app only adopted, a bridge
 *  with no `available`, a refusal and any answer but `true` read as no. */
export async function desktopGatewayRestartAvailable(): Promise<boolean> {
  const bridge = typeof window === 'undefined' ? undefined : window.gatewayRestartAPI
  if (typeof bridge?.available !== 'function') return false
  try {
    return (await bridge.available()) === true
  } catch {
    return false
  }
}

/**
 * Restart the gateway through the desktop app. `confirm` runs first and throws to
 * stop: the running-work question (`api.confirmRestartIfWorkRunning`), which also
 * passes on the gateway's refusal while a worktree removal or a cutover runs.
 * Resolves `{ok: true, status: "restarting"}` once the app has taken the restart:
 * its splash then replaces this page. An app that cannot restart now, or a bridge
 * that fails, rejects with an `ApiError` (409, `desktop_restart_unavailable`), as
 * a refused POST does: no restart is coming.
 */
export async function restartGatewayThroughDesktopApp(
  confirm: () => Promise<void>,
): Promise<{ ok: true; status: 'restarting' }> {
  await confirm()
  const bridge = typeof window === 'undefined' ? undefined : window.gatewayRestartAPI
  const answer = typeof bridge?.restart === 'function'
    ? await bridge.restart().catch(() => 'unavailable')
    : 'unavailable'
  if (answer === 'restarting') return { ok: true, status: 'restarting' }
  const error = i18nT('pages.settings.aboutPanel.desktop_restart_unavailable')
  throw new ApiError(409, error, JSON.stringify({ ok: false, error, code: 'desktop_restart_unavailable' }))
}
