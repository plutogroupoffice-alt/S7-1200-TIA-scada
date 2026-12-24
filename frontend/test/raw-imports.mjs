// Match Vite's ?raw import for the physical tag list in Node component tests.
import { registerHooks } from 'node:module';
import { readFileSync } from 'node:fs';
registerHooks({
  load(url, context, nextLoad) {
    if (!url.endsWith('/IO.csv?raw')) return nextLoad(url, context);
    const text = readFileSync(new URL(url), 'utf8');
    return {shortCircuit:true, format:'module', source:`export default ${JSON.stringify(text)}`};
  }
});
