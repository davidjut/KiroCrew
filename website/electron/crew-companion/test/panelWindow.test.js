/**
 * The companion's panel window: how it goes on every Space.
 *
 * Electron is STUBBED: this pins the calls the module makes, not the compositor.
 * On macOS, `setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true })`
 * without `skipTransformProcessType` turns the app into an accessory, and the
 * panel keeps that on purpose: it is a plain window, not a panel, and a plain
 * window of a regular app does not show over another app's full-screen Space.
 * So every show puts the app back in the Dock.
 */

const test = require("node:test");
const assert = require("node:assert");
const fs = require("fs");
const os = require("os");
const path = require("path");
const Module = require("module");

/** Minimal Electron stand-in: enough to open the panel and observe its calls. */
function stubElectron() {
  const created = [];
  const dock = [];

  class FakeWindow {
    constructor(opts) {
      this.opts = opts;
      this.destroyed = false;
      this.shown = false;
      this.calls = [];
      this.allWorkspaces = [];
      this._once = {};
      this.webContents = { send: () => {}, getURL: () => "" };
      created.push(this);
    }
    loadURL() {}
    setVisibleOnAllWorkspaces(...args) { this.allWorkspaces.push(args); }
    setAlwaysOnTop(...args) { this.calls.push(["alwaysOnTop", ...args]); }
    setBounds(b) { this.calls.push(["setBounds", b]); }
    show() { this.shown = true; this.calls.push(["show"]); }
    showInactive() { this.shown = true; this.calls.push(["showInactive"]); }
    focus() { this.calls.push(["focus"]); }
    once(ev, cb) { this._once[ev] = cb; }
    on() {}
    fire(ev) { const cb = this._once[ev]; delete this._once[ev]; if (cb) cb(); }
    isDestroyed() { return this.destroyed; }
    destroy() { this.destroyed = true; }
  }

  const display = {
    id: 1,
    bounds: { x: 0, y: 0, width: 1440, height: 900 },
    workArea: { x: 0, y: 25, width: 1440, height: 875 },
  };
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), "cc-panel-test-"));
  const electron = {
    app: {
      getPath: () => userDataDir,
      on() {},
      setActivationPolicy: (policy) => dock.push(policy),
      dock: { show: () => dock.push("dock.show"), hide: () => dock.push("dock.hide") },
    },
    BrowserWindow: FakeWindow,
    screen: {
      getAllDisplays: () => [display],
      getPrimaryDisplay: () => display,
      getDisplayNearestPoint: () => display,
      getCursorScreenPoint: () => ({ x: 0, y: 0 }),
    },
    ipcMain: { on() {}, handle() {}, removeHandler() {} },
  };

  const realResolve = Module._resolveFilename;
  Module._resolveFilename = function (request, ...rest) {
    if (request === "electron") return "electron";
    return realResolve.call(this, request, ...rest);
  };
  require.cache.electron = { id: "electron", filename: "electron", loaded: true, exports: electron };

  return {
    created,
    dock,
    restore() {
      Module._resolveFilename = realResolve;
      delete require.cache.electron;
      fs.rmSync(userDataDir, { recursive: true, force: true });
    },
  };
}

/** The panel module and the overlay module it reads, loaded against the current stub. */
function loadPanel() {
  const dir = path.join(__dirname, "..");
  for (const f of ["panelWindow.js", "petOverlay.js", "pageUrl.js"]) {
    delete require.cache[require.resolve(path.join(dir, f))];
  }
  return require(path.join(dir, "panelWindow.js"));
}

test("the panel keeps the process type change to show over full-screen apps, and every show puts the Dock tile back", (t) => {
  const orig = process.platform;
  Object.defineProperty(process, "platform", { value: "darwin", configurable: true });
  t.after(() => Object.defineProperty(process, "platform", { value: orig, configurable: true }));
  const stub = stubElectron();
  const panel = loadPanel();
  try {
    panel.setPanelTarget("http://localhost:5476", "");
    const win = panel.openPanelWindow({ x: 200, y: 200, width: 128, height: 128 });
    assert.ok(win, "the panel opened");
    assert.deepStrictEqual(win.allWorkspaces, [[true, { visibleOnFullScreen: true }]]);
    assert.deepStrictEqual(stub.dock, [], "nothing is put back before the panel shows");
    win.fire("ready-to-show");
    assert.strictEqual(win.shown, true, "shown once its first frame is ready");
    assert.ok(win.calls.some((c) => c[0] === "focus"), "a click on the companion opened it, so it takes the keys");
    assert.deepStrictEqual(stub.dock, ["regular", "dock.show"]);

    // Opened again: re-placed and brought forward, not rebuilt, and on every Space once.
    assert.strictEqual(panel.openPanelWindow({ x: 600, y: 200, width: 128, height: 128 }), win);
    assert.strictEqual(stub.created.length, 1);
    assert.strictEqual(win.allWorkspaces.length, 1);
    assert.deepStrictEqual(stub.dock, ["regular", "dock.show", "regular", "dock.show"]);
  } finally {
    panel.closePanelWindow();
    stub.restore();
  }
});
