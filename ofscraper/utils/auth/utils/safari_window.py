"""The window behind "Log In With Safari", for macOS' own script runner.

Safari itself can't be started with a profile of its own, and its files are
off limits without Full Disk Access. This is a window with Safari's engine
(WKWebView) and a store that's only kept in memory: nothing to install, allow
or delete, and Safari's own logins aren't touched.

The script gets the site, the name of x-bc in the site's localStorage, and
Safari's version. When the window closes it prints
``{"cookies": {name: value}, "token": ..., "agent": ..., "scripts": ...}``,
the last being the addresses of the page's scripts (``PAGE_SCRIPTS`` is
replaced by the expression for them).
"""

SCRIPT = r"""
ObjC.import("Cocoa");
ObjC.import("WebKit");

function run([site, tokenName, version]) {
  const host = site.split("/")[2];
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
  win.title = $("Log in to OnlyFans. Once you see your feed, close this window.");
  win.contentView = view;

  let open = true;
  ObjC.registerSubclass({
    name: "LoginDelegate",
    methods: {
      "windowWillClose:": { types: ["void", ["id"]], implementation: () => { open = false; } },
      // Quit in the Dock: end app.run below, so that the login is still printed
      "applicationShouldTerminate:": { types: ["int", ["id"]], implementation: () => { open = false; return 0; } },
      // a link that asks for a new window opens in this one
      "webView:createWebViewWithConfiguration:forNavigationAction:windowFeatures:": {
        types: ["id", ["id", "id", "id", "id"]],
        implementation: (_, __, action) => { view.loadRequest(action.request); return $(); },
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
    ["Login", [["Close", "performClose:", "w"], ["Quit", "performClose:", "q"]]],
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

  const found = { cookies: {}, token: null, agent: null, scripts: "" };
  const question = $(`JSON.stringify([location.host, localStorage.getItem(${JSON.stringify(tokenName)}), navigator.userAgent, PAGE_SCRIPTS])`);
  const look = () => {
    config.websiteDataStore.httpCookieStore.getAllCookies((jar) => {
      const cookies = {};
      for (const cookie of ObjC.unwrap(jar)) {
        const domain = ObjC.unwrap(cookie.domain).replace(/^\./, "");
        if (domain === host.split(":")[0]) cookies[ObjC.unwrap(cookie.name)] = ObjC.unwrap(cookie.value);
      }
      found.cookies = cookies;
    });
    view.evaluateJavaScriptCompletionHandler(question, (said) => {
      // nothing while a page loads; an age check can be on another site
      const [where, token, agent, scripts] = JSON.parse(ObjC.unwrap(said) || "[]");
      if (where === host && token) Object.assign(found, { token, agent, scripts });
    });
  };

  // app.run, not a loop of our own: without it macOS never makes the window
  // the active one, and clicks and keys don't reach the page
  ObjC.registerSubclass({
    name: "LoginTimer",
    methods: {
      "tick:": {
        types: ["void", ["id"]],
        implementation: () => {
          if (open) return look();
          app.stop(null);
          // stop only counts once another event comes in
          app.postEventAtStart($.NSEvent.otherEventWithTypeLocationModifierFlagsTimestampWindowNumberContextSubtypeData1Data2(
            $.NSEventTypeApplicationDefined, $.NSMakePoint(0, 0), 0, 0, 0, null, 0, 0, 0), true);
        },
      },
    },
  });
  $.NSTimer.scheduledTimerWithTimeIntervalTargetSelectorUserInfoRepeats(1, $.LoginTimer.alloc.init, "tick:", null, true);
  app.run;
  return JSON.stringify(found);
}
"""
