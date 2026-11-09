/* Offer setup on a fresh browser; preserve existing databases and signed-in users. */
window.rizqSetupReady = (async () => {
  'use strict';
  try {
    if (localStorage.getItem('rizq-setup-v1') || localStorage.getItem('rizq-user')) return true;
    // Older browsers cannot enumerate databases safely. Keep the till accessible;
    // the setup link remains available rather than risking an existing workspace.
    if (indexedDB.databases) {
      const databases = await indexedDB.databases();
      if (!databases.some(db => db.name === 'rizq-pos')) {
        location.replace('/setup/');
        return false;
      }
    }
  } catch { /* POS handles unavailable storage itself. */ }
  return true;
})();
