"""The window behind "Log In With Safari", for macOS' own script runner.

Safari itself can't be started with a profile of its own, and its files are
off limits without Full Disk Access. This is a window with Safari's engine
(WKWebView) and a store that's only kept in memory: nothing to install, allow
or delete, and Safari's own logins aren't touched.

Note: JXA's ``ObjC.registerSubclass`` cannot invoke Objective-C completion-handler
blocks, and ``/usr/bin/osascript`` lacks camera entitlements, so ``<input type="file">``
and webcam checks aren't supported in this window (users needing them are directed
to Chrome or Firefox).

The script gets the site, the name of what's read from the site's
localStorage (x-bc for OnlyFans), Safari's version and the site's name. When the window closes it prints
``{"cookies": {name: value}, "token": ..., "agent": ..., "scripts": ...}``,
the last being the addresses of the page's scripts (``PAGE_SCRIPTS`` is
replaced by the expression for them).
"""

SCRIPT = r"""
ObjC.import("Cocoa");
ObjC.import("WebKit");

function run([site, tokenName, version, siteName]) {
  const host = site.split("/")[2];
  const cookieHost = host.split(":")[0].toLowerCase();
  const app = $.NSApplication.sharedApplication;
  app.setActivationPolicy($.NSApplicationActivationPolicyRegular);

  // no autocorrect in this window: it would change an email address, and its
  // popup holds everything up until it's answered. Only for this process
  const settings = $.NSUserDefaults.standardUserDefaults;
  settings.removeVolatileDomainForName($.NSArgumentDomain);
  settings.setVolatileDomainForName($({
    WebAutomaticSpellingCorrectionEnabled: false, NSAutomaticSpellingCorrectionEnabled: false,
  }), $.NSArgumentDomain);

  const config = $.WKWebViewConfiguration.alloc.init;
  config.websiteDataStore = $.WKWebsiteDataStore.nonPersistentDataStore;
  // without this the site isn't told which browser it is
  config.applicationNameForUserAgent = $(`Version/${version} Safari/605.1.15`);

  const size = $.NSMakeRect(0, 0, 1100, 850);
  const view = $.WKWebView.alloc.initWithFrameConfiguration(size, config);
  const buttons = $.NSWindowStyleMaskTitled | $.NSWindowStyleMaskClosable
    | $.NSWindowStyleMaskMiniaturizable | $.NSWindowStyleMaskResizable;
  const win = $.NSWindow.alloc.initWithContentRectStyleMaskBackingDefer(size, buttons, $.NSBackingStoreBuffered, false);
  win.releasedWhenClosed = false;
  win.title = $(`Log in to ${siteName}. Once you see your feed, close this window.`);
  win.contentView = view;

  const found = { cookies: {}, token: null, agent: null, scripts: "" };
  const question = $(`JSON.stringify([location.host, localStorage.getItem(${JSON.stringify(tokenName)}), navigator.userAgent, PAGE_SCRIPTS])`);
  const popups = [];

  const readCookies = (done) => {
    config.websiteDataStore.httpCookieStore.getAllCookies((jar) => {
      try {
        const now = Date.now();
        const cookies = {};
        for (const cookie of ObjC.unwrap(jar) || []) {
          const domain = String(ObjC.unwrap(cookie.domain) || "").replace(/^\./, "").toLowerCase();
          if (domain !== cookieHost) continue;
          const expires = ObjC.unwrap(cookie.expiresDate);
          if (expires && expires.getTime() <= now) continue;
          cookies[ObjC.unwrap(cookie.name)] = ObjC.unwrap(cookie.value);
        }
        found.cookies = cookies;
      } catch (_) {}
      if (done) done();
    });
  };
  const look = () => {
    readCookies();
    for (const v of [view, ...popups.map((p) => p.view)]) {
      v.evaluateJavaScriptCompletionHandler(question, (said) => {
        try {
          // nothing while a page loads; an age check or OAuth popup can be on another site
          const [where, token, agent, scripts] = JSON.parse(ObjC.unwrap(said) || "[]");
          if (where === host && token) Object.assign(found, { token, agent, scripts });
        } catch (_) {}
      });
    }
  };

  let open = true;
  let stopping = false;
  const finish = () => {
    app.stop(null);
    // stop only counts once another event comes in
    app.postEventAtStart($.NSEvent.otherEventWithTypeLocationModifierFlagsTimestampWindowNumberContextSubtypeData1Data2(
      $.NSEventTypeApplicationDefined, $.NSMakePoint(0, 0), 0, 0, 0, null, 0, 0, 0), true);
  };

  ObjC.registerSubclass({
    name: "LoginDelegate",
    methods: {
      "windowWillClose:": {
        types: ["void", ["id"]],
        implementation: (note) => {
          const closed = note.object;
          if (closed.isEqual(win)) {
            look();
            open = false;
            for (const p of popups.slice()) p.win.close;
            return;
          }
          const i = popups.findIndex((p) => p.win.isEqual(closed));
          if (i >= 0) popups.splice(i, 1);
        },
      },
      // Quit in the Dock or Cmd+Q: end app.run below, so that the login is still printed
      "applicationShouldTerminate:": {
        types: ["unsigned long", ["id"]],
        implementation: () => {
          look();
          open = false;
          for (const p of popups.slice()) p.win.close;
          return 0;
        },
      },
      // a link or OAuth popup that asks for a new window gets its own WKWebView
      // using WebKit's configuration so window.opener and cookies are shared
      "webView:createWebViewWithConfiguration:forNavigationAction:windowFeatures:": {
        types: ["id", ["id", "id", "id", "id"]],
        implementation: (_, cfg) => {
          const popupSize = $.NSMakeRect(0, 0, 900, 750);
          const popupView = $.WKWebView.alloc.initWithFrameConfiguration(popupSize, cfg);
          popupView.UIDelegate = delegate;
          const popupWin = $.NSWindow.alloc.initWithContentRectStyleMaskBackingDefer(
            popupSize, buttons, $.NSBackingStoreBuffered, false,
          );
          popupWin.releasedWhenClosed = false;
          popupWin.title = win.title;
          popupWin.contentView = popupView;
          popupWin.delegate = delegate;
          popupWin.center;
          popupWin.makeKeyAndOrderFront(null);
          popups.push({ win: popupWin, view: popupView });
          return popupView;
        },
      },
      "webViewDidClose:": {
        types: ["void", ["id"]],
        implementation: (closedView) => {
          const p = popups.find((entry) => entry.view.isEqual(closedView));
          if (p) p.win.close;
        },
      },
    },
  });
  const delegate = $.LoginDelegate.alloc.init;
  win.delegate = delegate;
  app.delegate = delegate;
  view.UIDelegate = delegate;

  // the keys for these only work when a menu has them
  const bar = $.NSMenu.alloc.init;
  for (const [title, items] of [
    ["Login", [["Close", "performClose:", "w"], ["Quit", "terminate:", "q"]]],
    ["Edit", [["Undo", "undo:", "z"], ["Cut", "cut:", "x"], ["Copy", "copy:", "c"], ["Paste", "paste:", "v"], ["Select All", "selectAll:", "a"]]],
  ]) {
    const menu = $.NSMenu.alloc.initWithTitle($(title));
    for (const [name, action, key] of items) menu.addItemWithTitleActionKeyEquivalent($(name), action, $(key));
    const entry = $.NSMenuItem.alloc.init;
    entry.submenu = menu;
    bar.addItem(entry);
  }
  app.mainMenu = bar;

  win.center;
  win.makeKeyAndOrderFront(null);
  app.activateIgnoringOtherApps(true);
  view.loadRequest($.NSURLRequest.requestWithURL($.NSURL.URLWithString($(site))));

  // app.run, not a loop of our own: without it macOS never makes the window
  // the active one, and clicks and keys don't reach the page
  ObjC.registerSubclass({
    name: "LoginTimer",
    methods: {
      "tick:": {
        types: ["void", ["id"]],
        implementation: () => {
          if (open) return look();
          if (stopping) return finish();
          stopping = true;
          readCookies(finish);
        },
      },
    },
  });
  $.NSTimer.scheduledTimerWithTimeIntervalTargetSelectorUserInfoRepeats(1, $.LoginTimer.alloc.init, "tick:", null, true);
  app.run;
  return JSON.stringify(found);
}
"""
