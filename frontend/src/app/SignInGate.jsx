import React, { useEffect, useState } from "react";

import { signIn } from "../api/access";
import { useApiClient, useDataRefresh } from "../api/ApiProvider";
import { errorSentence } from "../api/client";
import { Button } from "../ui/Button";
import { Field } from "../ui/Field";
import { SignedOutFrame } from "./SignedOutFrame";

/**
 * The page a person sees when the server says nobody is signed in on this
 * browser. The server keeps the session in a cookie it sets on the answer;
 * nothing of it is held here.
 */
function SignInPage({ onSignedIn }) {
  const client = useApiClient();
  const [login, setLogin] = useState("");
  const [password, setPassword] = useState("");
  const [loginError, setLoginError] = useState(null);
  const [passwordError, setPasswordError] = useState(null);
  const [error, setError] = useState(null);
  const [checking, setChecking] = useState(false);

  async function submit(event) {
    event.preventDefault();
    const name = login.trim();
    setLoginError(name ? null : "Enter your login.");
    setPasswordError(password ? null : "Enter your password.");
    setError(null);
    if (!name || !password) return;
    setChecking(true);
    try {
      await signIn(client, { login: name, password });
    } catch (caught) {
      setChecking(false);
      // The server's own sentence: a wrong login or password, or too many tries.
      setError(errorSentence(caught));
      return;
    }
    onSignedIn();
  }

  return (
    <SignedOutFrame
      title="Sign in"
      // The button says it, right under the two fields.
      hideTitle
      foot="An administrator makes your account and gives you a link to set your password."
    >
      <form className="centred-card__form" onSubmit={submit} noValidate>
        <Field
          label="Login"
          autoComplete="username"
          autoCapitalize="none"
          spellCheck={false}
          value={login}
          onChange={(event) => {
            setLogin(event.target.value);
            setLoginError(null);
            setError(null);
          }}
          error={loginError}
          required
          autoFocus
        />
        <Field
          label="Password"
          type="password"
          autoComplete="current-password"
          value={password}
          onChange={(event) => {
            setPassword(event.target.value);
            setPasswordError(null);
            setError(null);
          }}
          error={passwordError}
          required
        />
        {error ? (
          <p className="notice notice--error" role="alert">
            {error}
          </p>
        ) : null}
        <Button type="submit" variant="primary" className="centred-card__submit" disabled={checking}>
          {checking ? "Signing in…" : "Sign in"}
        </Button>
      </form>
    </SignedOutFrame>
  );
}

/**
 * Shows the application until the server answers that nobody is signed in,
 * then the sign-in page in its place. That covers the first visit and a
 * session that ends while the dashboard is open.
 */
export function SignInGate({ children }) {
  const client = useApiClient();
  const { refresh } = useDataRefresh();
  const [locked, setLocked] = useState(false);

  useEffect(() => client.onUnauthorized(() => setLocked(true)), [client]);

  if (!locked) return children;
  return (
    <SignInPage
      onSignedIn={() => {
        setLocked(false);
        refresh();
      }}
    />
  );
}
