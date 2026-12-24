// Sign-in for the deployed dashboard: Cognito's hosted page with the
// authorization code flow and PKCE. Local and demo mode never load a session.
(() => {
  const PENDING_KEY = "job-finder-sign-in";
  const SESSION_KEY = "job-finder-session";
  const RENEW_EARLY_MS = 60000;
  const SIGN_IN_REQUIRED = "Sign in to continue.";

  const base64Url = (bytes) => btoa(String.fromCharCode(...bytes)).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
  const randomValue = () => base64Url(crypto.getRandomValues(new Uint8Array(32)));

  function read(key) {
    try { return JSON.parse(sessionStorage.getItem(key)); } catch (_error) { return null; }
  }

  // Tokens stay in sessionStorage so closing the tab ends the session.
  globalThis.createAuth = ({ url, clientId, scope }, { onSignedOut = () => {} } = {}) => {
    const redirectUri = `${location.origin}/`;
    let session = read(SESSION_KEY);
    let renewal = null;

    function store(tokens, refreshToken) {
      session = {
        accessToken: tokens.access_token,
        refreshToken: tokens.refresh_token || refreshToken,
        expiresAt: Date.now() + tokens.expires_in * 1000,
      };
      sessionStorage.setItem(SESSION_KEY, JSON.stringify(session));
    }

    function clear() {
      session = null;
      sessionStorage.removeItem(SESSION_KEY);
    }

    function post(path, values, options = {}) {
      return fetch(`${url}${path}`, {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({ client_id: clientId, ...values }).toString(),
        ...options,
      });
    }

    async function signIn() {
      const verifier = randomValue();
      const state = randomValue();
      const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
      sessionStorage.setItem(PENDING_KEY, JSON.stringify({ state, verifier }));
      location.assign(`${url}/oauth2/authorize?${new URLSearchParams({
        response_type: "code", client_id: clientId, redirect_uri: redirectUri, scope, state,
        code_challenge_method: "S256", code_challenge: base64Url(new Uint8Array(digest)),
      })}`);
    }

    // Finish a sign-in if this page load is the redirect back from Cognito.
    async function completeSignIn() {
      const query = new URLSearchParams(location.search);
      if (!query.has("code") && !query.has("error")) return;
      const pending = read(PENDING_KEY);
      sessionStorage.removeItem(PENDING_KEY);
      history.replaceState(null, "", location.pathname);
      // A mismatch means this browser tab did not start the sign-in.
      if (!pending || query.get("state") !== pending.state) throw new Error("That sign-in link has expired. Please sign in again.");
      if (query.has("error")) throw new Error("Sign-in was not completed. Please try again.");
      const response = await post("/oauth2/token", {
        grant_type: "authorization_code", code: query.get("code"), redirect_uri: redirectUri, code_verifier: pending.verifier,
      });
      if (!response.ok) throw new Error("Sign-in could not be completed. Please try again.");
      store(await response.json());
    }

    async function renew() {
      const current = session;
      const response = await post("/oauth2/token", { grant_type: "refresh_token", refresh_token: current.refreshToken });
      // Signed out while waiting: do not bring the session back.
      if (session !== current) throw new Error(SIGN_IN_REQUIRED);
      if (response.ok) return store(await response.json(), current.refreshToken);
      // Only a refusal ends the session; an outage or rate limit can be retried.
      if (![400, 401].includes(response.status)) throw new Error(`Could not renew your sign-in (${response.status}). Try again.`);
      clear();
      onSignedOut("Your session has ended. Please sign in again.");
      throw new Error(SIGN_IN_REQUIRED);
    }

    // Parallel requests share one renewal.
    function renewOnce() {
      renewal ||= renew().finally(() => { renewal = null; });
      return renewal;
    }

    async function authorizedFetch(target, options = {}) {
      const send = () => fetch(target, { ...options, headers: { ...options.headers, Authorization: `Bearer ${session.accessToken}` } });
      if (!session) throw new Error(SIGN_IN_REQUIRED);
      if (Date.now() > session.expiresAt - RENEW_EARLY_MS) await renewOnce();
      const sentToken = session.accessToken;
      const response = await send();
      if (response.status !== 401) return response;
      if (session?.accessToken === sentToken) await renewOnce();
      if (!session) throw new Error(SIGN_IN_REQUIRED);
      return send();
    }

    async function signOut() {
      const refreshToken = session?.refreshToken;
      clear();
      if (refreshToken) {
        try { await post("/oauth2/revoke", { token: refreshToken }, { keepalive: true }); } catch (_error) { /* Leaving anyway. */ }
      }
      location.assign(`${url}/logout?${new URLSearchParams({ client_id: clientId, logout_uri: redirectUri })}`);
    }

    return { signIn, signOut, completeSignIn, fetch: authorizedFetch, signedIn: () => Boolean(session) };
  };
})();
