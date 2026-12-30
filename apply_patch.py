#!/usr/bin/env python3
"""iOS 16.1.2 / TrollStore adaptation patch for ldjx7/multi-agent-account-manager.

Usage:
    python3 apply_patch.py [repo_root]          # apply the patch in place
    python3 apply_patch.py [repo_root] --check  # report only, write nothing

What it changes (all idempotent):
1. src/proxy_geo.ts
   Replaces every regex negative lookbehind `(?<![a-zA-Z])` with
   `(?:^|[^a-zA-Z])`. Safari/WKWebView only parses lookbehind from 16.4;
   on iOS 16.1.2 the literal is a SyntaxError that kills the whole bundle.
   These patterns are only used with .test(), so consuming the preceding
   character does not change the match result.
   Afterwards the whole src/ tree is scanned and the script fails if any
   lookbehind remains.
2. src-tauri/capabilities/manager.json
   Adds the notification plugin permissions that the official build calls
   (is_permission_granted was rejected by ACL):
     notification:allow-is-permission-granted
     notification:allow-request-permission
     notification:allow-notify
3. src/styles.css
   Appends an @supports fallback for the two custom properties defined
   with color-mix() (Safari 16.2+). Other color-mix declarations simply
   drop out on 16.1.2 and are cosmetic only.
4. AccountWebViewController.swift
   On iOS < 17, WKWebsiteDataStore.proxyConfigurations does not exist, and
   upstream fails the whole web session when the account has a proxy
   (proxy pool node or independent proxy): "web account proxies require
   iOS 17". Replace that hard failure with a direct-connection fallback:
   the web page opens without a per-account proxy (system VPN / WiFi
   proxy still applies), while protocol traffic keeps using the pool.
"""
import json
import pathlib
import re
import sys

LOOKBEHIND = "(?<![a-zA-Z])"
REPLACEMENT = "(?:^|[^a-zA-Z])"
NOTIFICATION_PERMISSIONS = [
    "notification:allow-is-permission-granted",
    "notification:allow-request-permission",
    "notification:allow-notify",
]
SWIFT_PROXY_FAILURE = """    } else {
      if let proxyRaw = spec.proxyUrl, !proxyRaw.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
        AccountSessionCoordinator.shared.emitSessionFailed(
          spec: spec,
          reason: AccountSessionLanguage.text("网页账号代理需要 iOS 17 或更新版本", "Web account proxies require iOS 17 or later")
        )
        dismissSafely()
        return
      }
      dataStore = WKWebsiteDataStore.nonPersistent()
    }"""
SWIFT_PROXY_FALLBACK = """    } else {
      // iOS 16.1.2 patch: proxyConfigurations is iOS 17+, so the web page
      // cannot take the per-account proxy. Open it direct instead of
      // failing the session; protocol traffic still uses the proxy pool.
      dataStore = WKWebsiteDataStore.nonPersistent()
    }"""
CSS_FALLBACK = """
/* iOS 16.1.2 fallback: color-mix() needs Safari 16.2+ */
@supports not (background: color-mix(in srgb, red 50%, blue)) {
  :root {
    --wx-list-active: rgba(0, 100, 224, 0.16);
  }
}
"""


def main() -> int:
    args = [a for a in sys.argv[1:] if a != "--check"]
    check_only = "--check" in sys.argv[1:]
    root = pathlib.Path(args[0] if args else ".").resolve()

    proxy_geo = root / "src" / "proxy_geo.ts"
    capabilities = root / "src-tauri" / "capabilities" / "manager.json"
    styles = root / "src" / "styles.css"
    webview_swift = (
        root
        / "src-tauri"
        / "plugins"
        / "account-session"
        / "ios"
        / "Sources"
        / "AccountWebViewController.swift"
    )
    for path in (proxy_geo, capabilities, styles, webview_swift):
        if not path.is_file():
            print(f"missing expected file: {path}", file=sys.stderr)
            return 1

    # 1. proxy_geo.ts lookbehind rewrite
    text = proxy_geo.read_text(encoding="utf-8")
    count = text.count(LOOKBEHIND)
    print(f"proxy_geo.ts: {count} lookbehind occurrence(s)")
    if count and not check_only:
        proxy_geo.write_text(text.replace(LOOKBEHIND, REPLACEMENT), encoding="utf-8")
        print(f"proxy_geo.ts: replaced {count}")

    # scan the whole frontend for any remaining lookbehind
    remaining = []
    for path in sorted((root / "src").rglob("*")):
        if path.suffix not in {".ts", ".tsx", ".js", ".jsx", ".mjs"}:
            continue
        body = path.read_text(encoding="utf-8", errors="ignore")
        if check_only and path == proxy_geo:
            body = body.replace(LOOKBEHIND, REPLACEMENT)
        for match in re.finditer(r"\(\?<[=!]", body):
            line = body.count("\n", 0, match.start()) + 1
            remaining.append(f"{path.relative_to(root)}:{line}")
    if remaining:
        print("lookbehind still present:", file=sys.stderr)
        for item in remaining:
            print(f"  {item}", file=sys.stderr)
        return 1
    print("src/: no regex lookbehind remains")

    # 2. notification ACL permissions
    data = json.loads(capabilities.read_text(encoding="utf-8"))
    permissions = data.setdefault("permissions", [])
    missing = [p for p in NOTIFICATION_PERMISSIONS if p not in permissions]
    print(f"manager.json: {len(missing)} notification permission(s) to add")
    if missing and not check_only:
        permissions.extend(missing)
        capabilities.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(f"manager.json: added {missing}")

    # 3. color-mix fallback
    css = styles.read_text(encoding="utf-8")
    has_fallback = "iOS 16.1.2 fallback" in css
    print(f"styles.css: color-mix fallback {'present' if has_fallback else 'missing'}")
    if not has_fallback and not check_only:
        styles.write_text(css.rstrip("\n") + "\n" + CSS_FALLBACK, encoding="utf-8")
        print("styles.css: fallback appended")

    # 4. iOS < 17 web session proxy hard failure -> direct fallback
    swift = webview_swift.read_text(encoding="utf-8")
    if SWIFT_PROXY_FALLBACK in swift:
        print("AccountWebViewController.swift: iOS 16 proxy fallback present")
    elif SWIFT_PROXY_FAILURE in swift:
        print("AccountWebViewController.swift: iOS 17 proxy failure block found")
        if not check_only:
            webview_swift.write_text(
                swift.replace(SWIFT_PROXY_FAILURE, SWIFT_PROXY_FALLBACK),
                encoding="utf-8",
            )
            print("AccountWebViewController.swift: replaced with direct fallback")
    else:
        print(
            "AccountWebViewController.swift: neither failure block nor "
            "fallback found; upstream changed, patch needs review",
            file=sys.stderr,
        )
        return 1

    print("check only, nothing written" if check_only else "patch applied")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
