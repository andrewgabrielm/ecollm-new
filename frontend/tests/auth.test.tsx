import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { ApiError } from "../src/api/client";
import { answer, defaultModels, fakeApi, signedInUser } from "./fixtures";

const signedOut = { authenticated: false };

describe("accounts and per-user workspace state", () => {
  it("shows the sign-in page until a session exists, then the workspace", async () => {
    const api = fakeApi();
    vi.mocked(api.getAuthMe).mockResolvedValue(signedOut);
    const user = userEvent.setup();
    render(<App api={api} />);
    await screen.findByRole("heading", { name: "Welcome back" });
    expect(screen.queryByLabelText("Your message")).toBeNull();
    const submit = screen.getByRole("button", { name: "Sign in" });
    await user.type(screen.getByLabelText("Username"), "synthetic-user");
    await user.type(screen.getByLabelText("Password"), "short");
    expect(submit).toBeDisabled();
    await user.type(screen.getByLabelText("Password"), "-enough");
    await user.click(submit);
    expect(api.login).toHaveBeenCalledWith("synthetic-user", "short-enough");
    await screen.findByLabelText("Your message");
  });

  it("requires matching passwords to register", async () => {
    const api = fakeApi();
    vi.mocked(api.getAuthMe).mockResolvedValue(signedOut);
    vi.mocked(api.getAuthStatus).mockResolvedValue({
      registration_open: true,
      has_users: false,
    });
    const user = userEvent.setup();
    render(<App api={api} />);
    // With no accounts yet, the page opens straight on registration.
    await screen.findByRole("heading", { name: "Create your account" });
    await user.type(screen.getByLabelText("Username"), "new-user");
    await user.type(screen.getByLabelText("Password"), "password-one");
    await user.type(screen.getByLabelText("Confirm password"), "password-two");
    expect(screen.getByText("Passwords do not match.")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Create account" }),
    ).toBeDisabled();
    expect(api.register).not.toHaveBeenCalled();
  });

  it("restores mode, task hint and last conversation for the account", async () => {
    const api = fakeApi();
    vi.mocked(api.getWorkspaceState).mockResolvedValue({
      mode: "ask_before_cloud",
      sensitivity_scope: "non_sensitive",
      task_hint: "code",
      last_conversation_id: "22222222-2222-4222-8222-222222222222",
    });
    vi.mocked(api.readConversation).mockResolvedValue([
      {
        role: "user",
        content: "an earlier synthetic question",
        model_id: null,
      },
    ]);
    render(<App api={api} />);
    await screen.findByText("an earlier synthetic question");
    expect(screen.getByRole("radio", { name: "Ask first" })).toHaveAttribute(
      "aria-checked",
      "true",
    );
    expect(screen.getByLabelText("Task")).toHaveValue("code");
  });

  it("saves workspace choices (never message text) when they change", async () => {
    const api = fakeApi();
    const user = userEvent.setup();
    render(<App api={api} />);
    await screen.findByText("Mock broker connected");
    await user.click(screen.getByRole("radio", { name: "Cloud" }));
    await waitFor(() =>
      expect(api.saveWorkspaceState).toHaveBeenLastCalledWith(
        expect.objectContaining({ mode: "cloud_only" }),
      ),
    );
    const saved = vi.mocked(api.saveWorkspaceState).mock.calls.at(-1)?.[0];
    expect(Object.keys(saved ?? {}).sort()).toEqual([
      "last_conversation_id",
      "mode",
      "sensitivity_scope",
      "task_hint",
    ]);
  });

  it("sends the selected composer mode with the message", async () => {
    const api = fakeApi();
    const user = userEvent.setup();
    render(<App api={api} />);
    await screen.findByText("Mock broker connected");
    await user.click(screen.getByRole("radio", { name: "Auto cloud" }));
    await user.type(screen.getByLabelText("Your message"), "Synthetic ask");
    await user.click(screen.getByRole("button", { name: "Send message" }));
    expect(api.chat).toHaveBeenCalledWith(
      expect.objectContaining({ mode: "auto_cloud" }),
      expect.anything(),
    );
  });

  it("signing out clears the conversation from the screen", async () => {
    const api = fakeApi();
    vi.mocked(api.chat).mockResolvedValue({
      ...answer,
      answer: "Synthetic reply",
    });
    const user = userEvent.setup();
    render(<App api={api} />);
    await screen.findByText("Mock broker connected");
    await user.type(screen.getByLabelText("Your message"), "Private-ish");
    await user.click(screen.getByRole("button", { name: "Send message" }));
    await screen.findByText("Synthetic reply");
    await user.click(screen.getByRole("button", { name: /synthetic-user/ }));
    await user.click(screen.getByRole("button", { name: "Sign out" }));
    await screen.findByRole("heading", { name: "Welcome back" });
    expect(screen.queryByText("Synthetic reply")).toBeNull();
  });

  it("returns to sign-in when the session expires mid-use", async () => {
    const api = fakeApi();
    vi.mocked(api.chat).mockRejectedValue(new ApiError("unauthenticated"));
    const user = userEvent.setup();
    render(<App api={api} />);
    await screen.findByText("Mock broker connected");
    await user.type(screen.getByLabelText("Your message"), "Hello");
    await user.click(screen.getByRole("button", { name: "Send message" }));
    expect(
      await screen.findByText("Your session has ended. Please sign in again."),
    ).toBeInTheDocument();
    expect(signedInUser.authenticated).toBe(true);
  });

  it("hides self-registration once the owner exists", async () => {
    const api = fakeApi();
    vi.mocked(api.getAuthMe).mockResolvedValue(signedOut);
    render(<App api={api} />);
    expect(
      await screen.findByText(/Ask the device owner to create one/),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Create an account" }),
    ).toBeNull();
  });

  it("offers cloud settings when a cloud request cannot be served", async () => {
    const api = fakeApi();
    vi.mocked(api.chat).mockRejectedValue(new ApiError("unavailable"));
    const user = userEvent.setup();
    render(<App api={api} />);
    await screen.findByText("Mock broker connected");
    await user.click(screen.getByRole("radio", { name: "Cloud" }));
    await user.type(screen.getByLabelText("Your message"), "Hello");
    await user.click(screen.getByRole("button", { name: "Send message" }));
    await user.click(
      await screen.findByRole("button", { name: "Open cloud settings" }),
    );
    expect(await screen.findByRole("tab", { name: "Cloud" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
  });

  it("sends the chosen local model with the message", async () => {
    const api = fakeApi();
    vi.mocked(api.listModels).mockResolvedValue({
      ...defaultModels,
      models: ["mock-general", "mock-specialist"].map((id) => ({
        id,
        runtime_tag: `${id}:synthetic`,
        family: "mock",
        tasks: [],
        status: "active" as const,
        installable: false,
        suggested: false,
        license_status: "approved" as const,
        restart_required: false,
      })),
    });
    const user = userEvent.setup();
    render(<App api={api} />);
    await screen.findByText("Mock broker connected");
    await user.selectOptions(
      await screen.findByLabelText("Model"),
      "mock-specialist",
    );
    await user.type(screen.getByLabelText("Your message"), "Hi");
    await user.click(screen.getByRole("button", { name: "Send message" }));
    expect(api.chat).toHaveBeenCalledWith(
      expect.objectContaining({ preferred_model_id: "mock-specialist" }),
      expect.anything(),
    );
  });
});
