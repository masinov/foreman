import React, { useState } from "react";

import { approveDeviceSignIn, getDeviceSignIn, getSession, refuseDeviceSignIn } from "../../api/access";
import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { useNavigate, useRoute } from "../../app/router";
import { Button } from "../../ui/Button";
import { CentredCard } from "../../ui/CentredCard";
import { Field } from "../../ui/Field";
import { formatDayTime } from "../../ui/format";
import { Mono } from "../../ui/Mono";

/**
 * Type the code the terminal shows. The code goes into the address, so the
 * page for it can be reloaded; `onSame` runs when it is the code already there.
 */
function CodeForm({ current = "", label = "Continue", onSame }) {
  const navigate = useNavigate();
  const [code, setCode] = useState("");
  const [error, setError] = useState(null);

  function submit(event) {
    event.preventDefault();
    const typed = code.trim();
    if (!typed) {
      setError("Enter the code your terminal shows.");
      return;
    }
    if (typed === current) onSame?.();
    else navigate(paths.device(typed));
  }

  return (
    <form className="centred-card__form" onSubmit={submit} noValidate>
      <Field
        label="Code"
        hint={
          <>
            The code <Mono>foreman login</Mono> shows in your terminal, for example ABCD-EFGH.
          </>
        }
        autoComplete="off"
        autoCapitalize="characters"
        spellCheck={false}
        value={code}
        onChange={(event) => {
          setCode(event.target.value);
          setError(null);
        }}
        error={error}
        required
        autoFocus
      />
      <Button type="submit" variant="primary" className="centred-card__submit">
        {label}
      </Button>
    </form>
  );
}

/** One waiting sign-in: what is asked, and the person's answer to it. */
function DeviceRequest({ code }) {
  const client = useApiClient();
  const request = useResource(["device-sign-in", code], (api, options) => getDeviceSignIn(api, code, options));
  const session = useResource(["session"], getSession);
  // "approved" or "refused", once the server took the answer.
  const [answered, setAnswered] = useState(null);
  const [sending, setSending] = useState(null);
  const [error, setError] = useState(null);
  // The code stopped waiting between opening the page and answering.
  const [gone, setGone] = useState(null);

  async function answer(approve) {
    setSending(approve ? "approve" : "refuse");
    setError(null);
    try {
      await (approve ? approveDeviceSignIn(client, code) : refuseDeviceSignIn(client, code));
      setAnswered(approve ? "approved" : "refused");
    } catch (caught) {
      if (caught?.status === 404) setGone(errorSentence(caught));
      else setError(errorSentence(caught));
    } finally {
      setSending(null);
    }
  }

  if (answered === "approved") {
    return (
      <p className="centred-card__text" role="status">
        The command line is signed in. You can close this page.
      </p>
    );
  }
  if (answered === "refused") {
    return (
      <p className="centred-card__text" role="status">
        You refused this sign-in. The command line is not signed in. You can close this page.
      </p>
    );
  }
  if (gone || request.error) {
    return (
      <>
        <p className="notice notice--error" role="alert">
          {gone || request.error}
        </p>
        <CodeForm
          current={code}
          label="Try this code"
          onSame={() => {
            setGone(null);
            request.reload();
          }}
        />
      </>
    );
  }
  if (!request.data) return null;

  const asked = request.data;
  const who = session.data;
  const since = formatDayTime(asked.created_at);
  return (
    <>
      <p>
        A command line{asked.client_name ? <> ({asked.client_name})</> : null} wants to sign in as{" "}
        {who ? (
          <>
            {who.name} (<span>{who.login}</span>)
          </>
        ) : (
          "you"
        )}
        . It will act as you in every project you are in.
      </p>
      <p className="centred-card__text">
        Code <Mono>{asked.user_code}</Mono>
        {since ? `, asked for ${since}` : null}.
      </p>
      <p className="centred-card__text">
        Approve only if this is the code you see in your own terminal. If you did not run <Mono>foreman login</Mono>, refuse.
      </p>
      {error ? (
        <p className="notice notice--error" role="alert">
          {error}
        </p>
      ) : null}
      <div className="centred-card__actions">
        <Button variant="primary" disabled={Boolean(sending)} onClick={() => answer(true)}>
          {sending === "approve" ? "Approving…" : "Approve"}
        </Button>
        <Button disabled={Boolean(sending)} onClick={() => answer(false)}>
          {sending === "refuse" ? "Refusing…" : "Refuse"}
        </Button>
      </div>
    </>
  );
}

/**
 * Where `foreman login` sends a person: they are signed in to the dashboard
 * and say whether the command line may sign in as them. The code is in the
 * address (`?code=`) or typed here. Nobody signed in sees the sign-in first
 * and comes back to this address.
 */
export function DevicePage() {
  const { query } = useRoute();
  const code = (query.get("code") || "").trim();
  return (
    <CentredCard title="Sign in the command line">
      {code ? (
        <DeviceRequest key={code} code={code} />
      ) : (
        <>
          <p className="centred-card__text">
            Run <Mono>foreman login</Mono> in your terminal and type the code it shows.
          </p>
          <CodeForm />
        </>
      )}
    </CentredCard>
  );
}
