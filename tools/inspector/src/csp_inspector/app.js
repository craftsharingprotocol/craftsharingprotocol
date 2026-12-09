import {createInspector} from "./frontend/inspector.js";

const inspector = createInspector({document, fetch: (...args) => fetch(...args)});
inspector.preview.showMode();
void inspector.methods.loadMethods();
