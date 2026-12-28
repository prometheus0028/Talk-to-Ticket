import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

test("login page renders cleanly and passes automated accessibility scan", async ({ page }) => {
  await page.goto("/login");
  await expect(page.getByRole("heading", { name: "Talk to Ticket" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Fill Demo Admin" })).toBeVisible();
  const axe = await new AxeBuilder({ page }).analyze();
  expect(axe.violations).toEqual([]);
});

test("authenticated demo admin sees Jira-synced team members and no manual Add Team Member form", async ({ page }) => {
  await page.goto("/login");
  await page.getByRole("button", { name: "Fill Demo Admin" }).click();
  await page.locator("form").getByRole("button", { name: "Sign in" }).click();

  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
  const overviewAxe = await new AxeBuilder({ page }).analyze();
  expect(overviewAxe.violations).toEqual([]);

  await page.getByRole("link", { name: "Audit & Settings" }).click();
  await expect(page.getByRole("heading", { name: "Audit & Settings" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Team Members Directory" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Add Team Member" })).toHaveCount(0);

  await page.getByRole("button", { name: "Sync from Jira" }).click();
  await expect(page.getByText("Maya Patel", { exact: true }).first()).toBeVisible();

  const settingsAxe = await new AxeBuilder({ page }).analyze();
  expect(settingsAxe.violations).toEqual([]);
});
