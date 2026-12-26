import React, { useState } from "react";

import { getPasswordLink, setPasswordWithLink } from "../../api/access";
import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { Link, useNavigate } from "../../app/router";
import { SignedOutFrame } from "../../app/SignedOutFrame";
import { Button } from "../../ui/Button";
import { Field } from "../../ui/Field";

/** The shortest password the server takes; it checks again. */
export const PASSWORD_MIN_LENGTH = 10;

function DeadLink({ sentence }) {
  return (
    <>
      <p className="notice notice--error" role="alert">
        {sentence}
      </p>
      <Link className="button button--primary centred-card__submit" href={paths.workspace()}>
        Go to sign in
      </Link>
    </>
  );
}

/**
 * Where the link an administrator gives a person leads: the person sets
 * their password and is signed in. Whoever opens it is not signed in, so the
 * page stands outside the sign-in and reads only who the link is for.
 */
export function SetPasswordPage({ params }) {
  const client = useApiClient();
  const navigate = useNavigate();
  const { secret } = params;
  const link = useResource(["password-link", secret], (api, options) => getPasswordLink(api, secret, options));
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [passwordError, setPasswordError] = useState(null);
  const [repeatError, setRepeatError] = useState(null);
  const [error, setError] = useState(null);
  // The link stopped working between opening the page and sending the form.
  const [dead, setDead] = useState(null);
  const [saving, setSaving] = useState(false);

  async function submit(event) {
    event.preventDefault();
    setError(null);
    if (password.length < PASSWORD_MIN_LENGTH) {
      setPasswordError(`A password is at least ${PASSWORD_MIN_LENGTH} characters.`);
      return;
    }
    if (password !== repeat) {
      setRepeatError("The two passwords are not the same.");
      return;
    }
    setSaving(true);
    try {
      await setPasswordWithLink(client, secret, password);
    } catch (caught) {
      setSaving(false);
      if (caught?.status === 404) setDead(errorSentence(caught));
      else if (caught?.field === "password") setPasswordError(errorSentence(caught));
      else setError(errorSentence(caught));
      return;
    }
    navigate(paths.workspace());
  }

  let body = null;
  if (dead || link.error) {
    body = <DeadLink sentence={dead || link.error} />;
  } else if (link.data) {
    const who = link.data;
    body = (
      <>
        <p className="centred-card__text">
          Set the password for {who.name} ({who.login}).
          {who.has_password ? " It replaces the one you have now." : null}
        </p>
        <form className="centred-card__form" onSubmit={submit} noValidate>
          <Field
            label="Password"
            type="password"
            autoComplete="new-password"
            hint={`At least ${PASSWORD_MIN_LENGTH} characters.`}
            value={password}
            onChange={(event) => {
              setPassword(event.target.value);
              setPasswordError(null);
            }}
            error={passwordError}
            required
            autoFocus
          />
          <Field
            label="Repeat password"
            type="password"
            autoComplete="new-password"
            value={repeat}
            onChange={(event) => {
              setRepeat(event.target.value);
              setRepeatError(null);
            }}
            error={repeatError}
            required
          />
          {error ? (
            <p className="notice notice--error" role="alert">
              {error}
            </p>
          ) : null}
          <Button type="submit" variant="primary" className="centred-card__submit" disabled={saving}>
            {saving ? "Setting…" : "Set password"}
          </Button>
        </form>
      </>
    );
  }

  return <SignedOutFrame title="Set your password">{body}</SignedOutFrame>;
}
