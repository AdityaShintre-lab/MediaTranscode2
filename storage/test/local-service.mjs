import { startStorage } from "./fixtures.mjs";
const port = Number(process.argv[2] || 0);
const mf = await startStorage({port});
console.log(JSON.stringify({url: (await mf.ready).origin}));
const stop = async () => {await mf.dispose(); process.exit(0);};
process.on("SIGINT", stop);
process.on("SIGTERM", stop);
await new Promise(() => {});
