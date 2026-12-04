import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { MaskTermsPanel } from "../src/components/MaskTermsPanel";
import { fakeApi } from "./fixtures";

describe("Always-mask words", () => {
  it("loads, edits and saves the account's word list", async () => {
    const api = fakeApi();
    vi.mocked(api.getMaskTerms).mockResolvedValue({
      terms: ["Acme Corp"],
      persisted: true,
    });
    const user = userEvent.setup();
    render(<MaskTermsPanel api={api} connection="ready" />);
    const box = await screen.findByLabelText("Words to always mask");
    expect(box).toHaveValue("Acme Corp");
    await user.type(box, "\nJane Doe, Project Falcon");
    await user.click(screen.getByRole("button", { name: "Save words" }));
    expect(api.saveMaskTerms).toHaveBeenCalledWith([
      "Acme Corp",
      "Jane Doe",
      "Project Falcon",
    ]);
    expect(
      await screen.findByText(/3 words will be masked/),
    ).toBeInTheDocument();
  });

  it("blocks saving entries that are too short", async () => {
    const api = fakeApi();
    const user = userEvent.setup();
    render(<MaskTermsPanel api={api} connection="ready" />);
    await user.type(await screen.findByLabelText("Words to always mask"), "x");
    expect(screen.getByRole("button", { name: "Save words" })).toBeDisabled();
    expect(screen.getByText(/1 too short/)).toBeInTheDocument();
  });

  it("says when the list cannot be stored securely", async () => {
    const api = fakeApi();
    vi.mocked(api.getMaskTerms).mockResolvedValue({
      terms: [],
      persisted: false,
    });
    render(<MaskTermsPanel api={api} connection="ready" />);
    expect(
      await screen.findByText(/lasts until the backend restarts/),
    ).toBeInTheDocument();
  });
});
