import { test, expect } from "@playwright/test";
test("employee submission, manager review, clarification and durable approval", async ({
  page,
}) => {
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const click = (name) =>
    page.getByRole("button", { name, exact: true }).first().click();
  async function login(key) {
    await page.goto("/app/");
    await page.getByLabel("Local access key").fill(key.repeat(40));
    await click("Open workspace");
    await expect(page.getByText("Approved spending")).toBeVisible();
  }
  await login("e");
  await expect(page.getByText("Workflow inspector")).toHaveCount(0);
  await click("New expense");
  await page
    .getByLabel("Receipt image")
    .setInputFiles("../data/fixtures/ocr/R019-clean.png");
  await page.getByLabel("Extraction mode").selectOption("replay");
  await page.getByLabel("Amount").fill("333.49");
  await page.getByLabel("Category").selectOption("airfare");
  await page.getByLabel("Expense date").fill("2026-04-08");
  await page.getByLabel("Business purpose").fill("Consulting visit");
  await click("Submit claim");
  await expect(page.getByAltText("Original receipt")).toBeVisible();
  await expect(page.getByLabel("Review action")).toHaveCount(0);
  await login("m");
  await page.screenshot({ path: "test-results/overview.png", fullPage: true });
  await click("Review queue");
  await page.getByLabel("Search claims").fill("zzz");
  await expect(page.getByText(/No matches/)).toBeVisible();
  await page.getByLabel("Search claims").fill("airfare");
  await page.locator("td button").first().click();
  await expect(page.getByLabel("Review action")).toBeVisible();
  if (await page.getByText("Ask assistant").count()) {
    await click("Ask assistant");
    await expect(page.getByText(/Source · signals/)).toBeVisible();
    await page.getByLabel("Question", { exact: true }).selectOption("brief");
    await click("Ask assistant");
    await expect(page.locator(".answer")).toContainText("If settled now");
    await page.getByLabel("Question", { exact: true }).selectOption("policy");
    await page
      .getByLabel("Policy question")
      .fill("Which itinerary is required?");
    await click("Ask assistant");
    await expect(page.locator(".answer")).toContainText("us-v1.json#AIRFARE");
  }
  await page.getByLabel("Message").fill("Who was the client?");
  await click("Send message");
  await expect(page.getByText(/EMP001 · Who/)).toBeVisible();
  await login("e");
  await click("Investigation");
  await page.getByLabel("Message").fill("Test customer");
  await click("Send message");
  await expect(page.getByText(/EMP002 · Test customer/)).toBeVisible();
  await login("m");
  await click("Investigation");
  await page.getByLabel("Review action").selectOption("corrections");
  await page.locator('input[name="receipt_number"]').fill("654816-19-verified");
  for (const field of [
    "business_purpose",
    "itinerary",
    "itemized",
    "personal",
    "already_paid",
    "exception",
    "split",
    "upgrade",
  ]) {
    await page
      .locator('select[name="' + field + '"]')
      .selectOption(
        ["business_purpose", "itinerary", "itemized"].includes(field)
          ? "yes"
          : field === "upgrade"
            ? "yes"
            : "no",
      );
  }
  await page
    .getByLabel("Decision justification")
    .fill("Verified itinerary and purpose");
  await click("Save and rerun checks");
  await expect(page.getByText(/Revision 1 · Click/)).toBeVisible();
  await expect(page.getByText(/Material edits by EMP001/)).toBeVisible();
  await expect(page.locator('option[value="approve"]')).toBeDisabled();
  await login("f");
  await click("Investigation");
  await page.getByLabel("Review action").selectOption("exceptions");
  await page.getByLabel("Supporting reference").fill("FIN-42");
  await page.getByRole("checkbox").check();
  await page
    .getByLabel("Decision justification")
    .fill("Approved cabin upgrade with documented authorization");
  await click("Authorize exceptions");
  await expect(page.getByText(/Authorized by EMP031/)).toBeVisible();
  await expect(page.locator('option[value="approve"]')).toBeDisabled();
  await login("m");
  await click("Investigation");
  await expect(page.locator('option[value="approve"]')).toBeDisabled();
  await login("n");
  await click("Investigation");
  await expect(page.getByText(/FIN-42/)).toBeVisible();
  await page.getByLabel("Review action").selectOption("approve");
  await page.getByLabel("Decision justification").fill("Evidence confirmed");
  await click("Confirm approve");
  await expect(page.locator(".badge")).toHaveText("approved");
  await click("Workflow inspector");
  await expect(page.getByText("Audit history")).toBeVisible();
  await expect(page.getByText("finalize", { exact: true })).toBeVisible();
  await page.screenshot({ path: "test-results/trace.png", fullPage: true });
  await click("AI evaluation");
  await expect(page.getByText("Policy retrieval")).toBeVisible();
  await expect(page.getByText("Decision benchmark")).toBeVisible();
  await expect(page.getByText(/0.936 F1/)).toBeVisible();
  await page.screenshot({ path: "test-results/metrics.png", fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  for (const name of [
    "AI evaluation",
    "Overview",
    "Review queue",
    "Investigation",
    "Workflow inspector",
    "Submit expense",
  ]) {
    await click(name);
    await expect(page.locator("section").first()).toBeVisible();
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
      name,
    ).toBeTruthy();
  }
  expect(errors).toEqual([]);
});

test("invalid credentials, unsupported upload, budget error, live OCR and rejection", async ({
  page,
}) => {
  const button = (name) =>
    page.getByRole("button", { name, exact: true }).first();
  await page.goto("/app/");
  await page.getByLabel("Local access key").fill("invalid");
  await button("Open workspace").click();
  await expect(page.getByRole("alert")).toBeVisible();
  await page.getByLabel("Local access key").fill("e".repeat(40));
  await button("Open workspace").click();
  await button("New expense").click();
  const upload = page.getByLabel("Receipt image");
  await upload.setInputFiles({
    name: "invalid.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("invalid"),
  });
  await expect(page.getByRole("alert")).toBeVisible();
  await upload.setInputFiles("../data/fixtures/ocr/R019-clean.png");
  await page.getByLabel("Amount").fill("350");
  await page.getByLabel("Category").selectOption("airfare");
  await page.getByLabel("Expense date").fill("2015-04-08");
  await page.getByLabel("Business purpose").fill("Site visit");
  await button("Submit claim").click();
  await expect(page.getByRole("alert")).toBeVisible();
  await page.getByLabel("Expense date").fill("2026-04-08");
  await button("Submit claim").click();
  await expect(page.getByText(/Claim minus receipt/)).toContainText("16.51");
  await page.goto("/app/");
  await page.getByLabel("Local access key").fill("m".repeat(40));
  await button("Open workspace").click();
  await button("Investigation").click();
  await expect(page.getByText(/Claim minus receipt/)).toBeVisible();
  await page.getByAltText("Original receipt").evaluate((img) => img.decode());
  await page.setViewportSize({ width: 1280, height: 1050 });
  await page.screenshot({ path: "test-results/discrepancy.png" });
  await page.getByLabel("Review action").selectOption("reject");
  await page
    .getByLabel("Decision justification")
    .fill("Receipt amount did not match");
  await button("Confirm reject").click();
  await expect(page.locator(".badge")).toHaveText("rejected");
});

test("verified employee transaction settles without a reviewer", async ({
  page,
}) => {
  const click = (name) =>
    page.getByRole("button", { name, exact: true }).first().click();
  await page.goto("/app/");
  await page.getByLabel("Local access key").fill("e".repeat(40));
  await click("Open workspace");
  await click("New expense");
  await page
    .getByLabel("Receipt image")
    .setInputFiles(process.env.TRANSPORT_IMAGE);
  await page.getByLabel("Extraction mode").selectOption("selective");
  await page.getByLabel("Amount").fill("34.64");
  await page.getByLabel("Category").selectOption("transport");
  await page.getByLabel("Expense date").fill("2026-12-18");
  await page.getByLabel("Business purpose").fill("Client site transfer");
  await click("Submit claim");
  await expect(page.locator(".badge")).toHaveText("approved");
  await expect(page.getByText("Enterprise records")).toHaveCount(0);
  await page.goto("/app/");
  await page.getByLabel("Local access key").fill("m".repeat(40));
  await click("Open workspace");
  await click("Investigation");
  await expect(page.getByText("Enterprise records")).toBeVisible();
  await expect(page.getByText("matched", { exact: true })).toBeVisible();
  await expect(page.getByText(/AUTH-20261218/)).toBeVisible();
});
