// Wait for first-run detection before React can create the cashier database.
// The static cashier-only launcher has no /web/ bridge; retain that fallback.
if (await (window.rizqSetupReady ?? true)) {
  await import('/assets/index-c3uFjRpt.js');
}
