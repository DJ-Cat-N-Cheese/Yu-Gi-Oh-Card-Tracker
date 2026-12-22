import { useEffect, useState } from "react";
import { RouterProvider } from "react-router/dom";

import { ConnectionError, messageOf } from "../api/errors";
import { useSession } from "../data/session";
import { Button } from "../ui/Button";
import { Logo } from "../ui/Logo";
import { Messages } from "../ui/Messages";
import { Empty } from "../ui/Page";
import { say } from "../ui/say";
import { reloadPage } from "../ui/reloadPage";
import { ConnectionLine } from "./ConnectionLine";
import { appRouter } from "./router";
import { useSignInPage } from "./signIn";

export function App() {
  return (
    <>
      <ConnectionLine />
      <Gate />
      <Messages />
    </>
  );
}

/** No page of the app is even loaded before the server has confirmed the session. */
function Gate() {
  const session = useSession();
  const [open, setOpen] = useState(false);
  if (session.data) {
    const { signed_in: signedIn, expired } = session.data;
    const keep = signedIn || (open && expired === true); // what was typed there must not be lost
    if (open !== keep) setOpen(keep);
    return (
      <>
        {keep && <RouterProvider router={appRouter()} />}
        {!signedIn && <SignIn again={keep} />}
      </>
    );
  }
  if (!session.error) return null; // answers within milliseconds; a loading picture would only flash
  const offline = session.error instanceof ConnectionError;
  return (
    <main className="alone">
      <Logo kind="animal" className="alone-mark" />
      <Empty
        icon="warning"
        title={offline ? "OpenYuGi cannot be reached" : messageOf(session.error)}
        action={!offline && <Button onClick={() => void session.refetch()}>Try again</Button>}
      >
        {offline && "Check that it is running and that this device is in the same network. This page opens by itself as soon as it answers."}
      </Empty>
    </main>
  );
}

/** The form in place of the page, or in front of it when the session has ended. */
function SignIn({ again }: { again: boolean }) {
  const { module: parts, failed } = useSignInPage(true);
  useEffect(() => {
    if (failed && again) say("Your session has ended. Copy what you typed, then reload the page to sign in again.", { bad: true });
  }, [failed, again]);
  if (parts) return again ? <parts.SignInAgain /> : <parts.SignInPage />;
  if (!failed || again) return null;
  return (
    <main className="alone">
      <Empty icon="warning" title="The sign-in page could not be loaded" action={<Button look="main" onClick={() => void reloadPage()}>Reload the page</Button>}>
        OpenYuGi was updated, or the connection was lost.
      </Empty>
    </main>
  );
}
