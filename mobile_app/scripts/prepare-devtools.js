const d = require('@react-native/debugger-shell');

d.unstable_prepareDebuggerShell()
  .then((result) => {
    process.stdout.write(JSON.stringify(result || {}));
    process.exit(result && result.code === 'success' ? 0 : 2);
  })
  .catch((err) => {
    console.error(err);
    process.exit(1);
  });
