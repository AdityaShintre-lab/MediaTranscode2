// Sign-in is only needed for the profile. Transcoding still uses the guest tab session.
const nameLabel = document.getElementById("profile-name");
const status = document.getElementById("profile-status");
const buttonSlot = document.getElementById("google-sign-in");
const signOut = document.getElementById("profile-sign-out");
const retry = document.getElementById("profile-retry");
let googleReady;
let loadingProfile;
let challengeExpires = 0;

async function requestProfile(path, options) {
  const response = await fetch("/api/auth/" + path, options);
  if (!(response.headers.get("content-type") || "").includes("application/json")) {
    throw new Error("Sign-in is temporarily unavailable. Try again.");
  }
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Sign-in is temporarily unavailable. Try again.");
  return data;
}

function loadGoogle() {
  googleReady ??= new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = "https://accounts.google.com/gsi/client";
    script.async = true;
    script.onload = () => {
      const api = window.google?.accounts?.id;
      if (api) resolve(api);
      else reject(new Error("The Google sign-in button could not load."));
    };
    script.onerror = () => {
      script.remove();
      reject(new Error("The Google sign-in button could not load."));
    };
    document.head.append(script);
  }).catch(error => {
    googleReady = undefined;
    throw error;
  });
  return googleReady;
}

function showProfile(profile) {
  nameLabel.textContent = profile?.name || "Guest workspace";
  signOut.hidden = !profile;
  retry.hidden = true;
  status.textContent = profile ? "Signed in with Google." : "";
  if (profile) {
    challengeExpires = 0;
    buttonSlot.replaceChildren();
  }
}

function showError(error) {
  status.textContent = error.message || "Sign-in is temporarily unavailable. Try again.";
  retry.hidden = false;
  challengeExpires = 0;
}

async function completeSignIn({ credential }) {
  challengeExpires = 0;
  buttonSlot.replaceChildren();
  status.textContent = "Signing in…";
  try {
    const data = await requestProfile("google", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ credential }),
    });
    showProfile(data.profile);
  } catch (error) {
    showError(error);
  }
}

async function loadProfile() {
  if (window.MEDIATRANSCODE_PREVIEW === true) {
    showProfile(null);
    status.textContent = "Sign-in is unavailable in this preview. You can continue as a guest.";
    return;
  }
  status.textContent = "Checking sign-in…";
  retry.hidden = true;
  const data = await requestProfile("session");
  showProfile(data.profile);
  if (data.profile) return;
  const originOk = Array.isArray(data.origins)
    ? data.origins.includes(location.origin)
    : data.origin === location.origin;
  if (!data.enabled || !originOk) {
    buttonSlot.replaceChildren();
    status.textContent = "Sign-in is unavailable here. You can continue as a guest.";
    return;
  }
  if (Date.now() < challengeExpires && buttonSlot.hasChildNodes()) return;

  buttonSlot.replaceChildren();
  status.textContent = "Loading Google sign-in…";
  const [google, challenge] = await Promise.all([
    loadGoogle(),
    requestProfile("challenge", { method: "POST" }),
  ]);
  google.initialize({
    client_id: challenge.clientId,
    nonce: challenge.nonce,
    callback: completeSignIn,
  });
  google.renderButton(buttonSlot, { theme: "outline", size: "large", text: "signin_with" });
  challengeExpires = Date.now() + 4 * 60 * 1000;
  status.textContent = "";
}

export function refreshProfile() {
  loadingProfile ??= loadProfile().catch(showError).finally(() => { loadingProfile = undefined; });
  return loadingProfile;
}

retry.addEventListener("click", refreshProfile);
signOut.addEventListener("click", async () => {
  signOut.disabled = true;
  try {
    await requestProfile("logout", { method: "POST" });
    await refreshProfile();
  } catch (error) {
    showError(error);
  } finally {
    signOut.disabled = false;
  }
});
