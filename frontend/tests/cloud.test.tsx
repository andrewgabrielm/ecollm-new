import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type {
  CloudDestinationInfo,
  CloudDestinations,
} from "../src/api/client";
import { CloudSettings } from "../src/components/CloudSettings";
import { fakeApi } from "./fixtures";

function destination(
  overrides: Partial<CloudDestinationInfo> = {},
): CloudDestinationInfo {
  return {
    model_id: "groq",
    model_version: "groq-v1",
    display_name: "Groq",
    endpoint: "https://api.groq.com/openai/v1/chat/completions",
    runtime_model: null,
    key_available: false,
    key_source: "none",
    ready: false,
    active: false,
    key_remembered: false,
    ...overrides,
  };
}
const summary = (
  rows: CloudDestinationInfo[],
  remember_supported = true,
): CloudDestinations => ({ destinations: rows, remember_supported });

describe("Cloud provider setup", () => {
  it("shows that nothing is ready and asks for a key first", async () => {
    const api = fakeApi();
    vi.mocked(api.getCloudDestinations).mockResolvedValue(
      summary([destination()]),
    );
    render(<CloudSettings api={api} connection="ready" />);
    expect(
      await screen.findByText(/No provider is ready yet/),
    ).toBeInTheDocument();
    expect(screen.getByText("Needs a key")).toBeInTheDocument();
    expect(screen.getByText("Add a key first.")).toBeInTheDocument();
  });

  it("saves a key with remember, then lists models and tests on choice", async () => {
    const api = fakeApi();
    const keyed = destination({
      key_available: true,
      key_source: "stored",
      key_remembered: true,
    });
    const ready = {
      ...keyed,
      runtime_model: "llama-3.3-70b",
      ready: true,
      active: true,
    };
    vi.mocked(api.getCloudDestinations).mockResolvedValue(
      summary([destination()]),
    );
    vi.mocked(api.setCloudKey).mockResolvedValue(summary([keyed]));
    vi.mocked(api.listCloudModels).mockResolvedValue({
      model_id: "groq",
      runtime_model: null,
      models: ["llama-3.3-70b", "mixtral"],
      reachable: true,
    });
    vi.mocked(api.setCloudModel).mockResolvedValue(summary([ready]));
    vi.mocked(api.testCloud).mockResolvedValue({
      model_id: "groq",
      ok: true,
      problem: null,
      models_available: 2,
    });
    const user = userEvent.setup();
    render(<CloudSettings api={api} connection="ready" />);
    await user.type(
      await screen.findByLabelText("API key for Groq"),
      "synthetic-key",
    );
    await user.click(screen.getByLabelText("Remember on this device"));
    await user.click(screen.getByRole("button", { name: "Save key" }));
    expect(api.setCloudKey).toHaveBeenCalledWith("groq", "synthetic-key", {
      remember: true,
    });
    expect(
      await screen.findByText(/Saved on this device \(encrypted/),
    ).toBeInTheDocument();
    await user.selectOptions(
      await screen.findByLabelText("Model for Groq"),
      "llama-3.3-70b",
    );
    expect(api.setCloudModel).toHaveBeenCalledWith("groq", "llama-3.3-70b");
    expect(
      await screen.findByText(/Connected — 2 models available/),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Cloud requests go to Groq (llama-3.3-70b)."),
    ).toBeInTheDocument();
    expect(screen.getByText("In use")).toBeInTheDocument();
  });

  it("explains a failing connection test", async () => {
    const api = fakeApi();
    vi.mocked(api.getCloudDestinations).mockResolvedValue(
      summary([destination({ key_available: true, key_source: "runtime" })]),
    );
    vi.mocked(api.listCloudModels).mockResolvedValue({
      model_id: "groq",
      runtime_model: null,
      models: [],
      reachable: false,
    });
    vi.mocked(api.testCloud).mockResolvedValue({
      model_id: "groq",
      ok: false,
      problem: "unreachable",
      models_available: 0,
    });
    const user = userEvent.setup();
    render(<CloudSettings api={api} connection="ready" />);
    expect(await screen.findByText(/session only/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Test connection" }));
    expect(
      await screen.findByText(/Could not reach the provider/),
    ).toBeInTheDocument();
  });

  it("hides remember when the OS secret store is unavailable", async () => {
    const api = fakeApi();
    vi.mocked(api.getCloudDestinations).mockResolvedValue(
      summary([destination()], false),
    );
    render(<CloudSettings api={api} connection="ready" />);
    await screen.findByLabelText("API key for Groq");
    expect(screen.queryByLabelText("Remember on this device")).toBeNull();
  });

  it("never echoes a pasted key into the page after saving", async () => {
    const api = fakeApi();
    vi.mocked(api.getCloudDestinations).mockResolvedValue(
      summary([destination()]),
    );
    vi.mocked(api.setCloudKey).mockResolvedValue(
      summary([destination({ key_available: true, key_source: "runtime" })]),
    );
    const user = userEvent.setup();
    const { container } = render(
      <CloudSettings api={api} connection="ready" />,
    );
    await user.type(
      await screen.findByLabelText("API key for Groq"),
      "SYNTHETIC-SECRET-KEY",
    );
    await user.click(screen.getByRole("button", { name: "Save key" }));
    await waitFor(() =>
      expect(container.innerHTML).not.toContain("SYNTHETIC-SECRET-KEY"),
    );
  });

  it("adds a provider from a preset", async () => {
    const api = fakeApi();
    vi.mocked(api.getCloudDestinations).mockResolvedValue(summary([]));
    vi.mocked(api.listCloudPresets).mockResolvedValue([
      {
        model_id: "openai",
        display_name: "OpenAI",
        endpoint: "https://api.openai.com/v1/chat/completions",
        health_endpoint: "https://api.openai.com/v1/models",
        note: "",
      },
    ]);
    vi.mocked(api.addCloudDestination).mockResolvedValue(
      summary([destination({ model_id: "openai", display_name: "OpenAI" })]),
    );
    const user = userEvent.setup();
    render(<CloudSettings api={api} connection="ready" />);
    await user.click(await screen.findByText("Add a provider"));
    await user.selectOptions(screen.getByLabelText("Provider"), "openai");
    await user.click(screen.getByRole("button", { name: "Add provider" }));
    expect(api.addCloudDestination).toHaveBeenCalledWith(
      expect.objectContaining({ model_id: "openai" }),
    );
    expect(
      await screen.findByLabelText("API key for OpenAI"),
    ).toBeInTheDocument();
  });
});
