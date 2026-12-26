// Fixed dummy origin so URL parsing detects absolute URLs and origin tricks.
const APP_ORIGIN = "http://app.invalid";
// Auth pages would cause redirect loops; API prefixes are not frontend pages.
const BLOCKED_PREFIXES = ["/login", "/register", "/bff", "/api"] as const;

function hasControlChar(value: string): boolean {
  // Reject ASCII control characters (tabs, newlines, null, DEL) that can split or confuse URLs.
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code <= 0x1f || code === 0x7f) {
      return true;
    }
  }
  return false;
}

export function sanitizeNext(value: string | null | undefined): string {
  // Require a single leading "/" and block backslashes/control chars before URL normalization.
  if (
    typeof value !== "string" ||
    !value.startsWith("/") ||
    value.startsWith("//") ||
    value.includes("\\") ||
    hasControlChar(value)
  ) {
    return "/";
  }

  let parsed: URL;
  try {
    parsed = new URL(value, APP_ORIGIN);
  } catch {
    return "/";
  }
  // Compare parsed origin instead of trusting only the text prefix.
  if (parsed.origin !== APP_ORIGIN) {
    return "/";
  }

  // Decode once (router keeps the encoded path) to catch encoded //, \, control chars, and blocked paths.
  let decodedPath: string;
  try {
    decodedPath = decodeURIComponent(parsed.pathname);
  } catch {
    return "/";
  }
  if (decodedPath.startsWith("//") || decodedPath.includes("\\") || hasControlChar(decodedPath)) {
    return "/";
  }

  const lower = decodedPath.toLowerCase();
  if (BLOCKED_PREFIXES.some((prefix) => lower === prefix || lower.startsWith(`${prefix}/`))) {
    return "/";
  }

  return `${parsed.pathname}${parsed.search}${parsed.hash}`;
}

export function getNextFromSearch(search: string): string {
  // Require exactly one next parameter so duplicate values cannot create ambiguity.
  const values = new URLSearchParams(search).getAll("next");
  return values.length === 1 ? sanitizeNext(values[0]) : "/";
}

export function buildAuthPath(path: "/login" | "/register", next: string): string {
  // Omit next when it resolves to "/" so plain auth URLs stay clean.
  const safe = sanitizeNext(next);
  return safe === "/" ? path : `${path}?next=${encodeURIComponent(safe)}`;
}
