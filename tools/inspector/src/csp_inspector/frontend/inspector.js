import {InspectorApi} from "./api.js";
import {InspectorView} from "./dom.js";
import {MediaPreviews} from "./media.js";
import {ResponseView} from "./response.js";
import {RequestEditor} from "./request-editor.js";
import {FileEditor} from "./files.js";
import {ValueLookups} from "./lookups.js";
import {RequestPreview} from "./preview.js";
import {MethodNavigation} from "./methods.js";
import {RequestExchange} from "./exchange.js";
import {RequestState} from "./state.js";
import {RequestDraft} from "./draft.js";

export function createInspector({document, fetch}) {
  const state = new RequestState({
    craftDocument: document.querySelector('meta[name="csp-inspector-craft-document-filename"]').content,
    craftManifest: document.querySelector('meta[name="csp-inspector-craft-manifest-filename"]').content,
    craftIndex: document.querySelector('meta[name="csp-inspector-craft-index-filename"]').content,
  });
  const ui = {
    methodsNode: document.getElementById("methods"),
    writeMethodsNode: document.getElementById("write-methods"),
    methodSelectNode: document.getElementById("method-select"),
    paramsNode: document.getElementById("params"),
    jsonEditorNode: document.getElementById("request-json"),
    requestExamplesNode: document.getElementById("request-examples"),
    requestBodyNode: document.querySelector(".request-body"),
    previewNode: document.getElementById("request-preview"),
    previewJsonNode: document.getElementById("json-preview"),
    previewRawNode: document.getElementById("raw-preview"),
    previewNoteNode: document.getElementById("preview-note"),
    requestStateNode: document.getElementById("request-state"),
    responseTitleNode: document.getElementById("response-title"),
    responseNode: document.getElementById("response"),
    jsonResponseNode: document.getElementById("json-response"),
    rawResponseNode: document.getElementById("raw-response"),
    displayModeNodes: [...document.getElementsByName("display-mode")],
    responseTimeNode: document.getElementById("response-time"),
    responseSizeNode: document.getElementById("response-size"),
    stdioUserNode: document.getElementById("stdio-user"),
    statusNode: document.getElementById("status"),
    sendNode: document.getElementById("send"),
    fileEditor: document.getElementById("file-editor"),
    fileList: document.getElementById("file-list"),
    filePath: document.getElementById("file-path"),
    fileEncoding: document.getElementById("file-encoding"),
    fileContent: document.getElementById("file-content"),
    fileStatus: document.getElementById("file-status"),
    lookupNode: document.getElementById("request-lookups"),
    lookupActions: document.getElementById("lookup-actions"),
    lookupStatus: document.getElementById("lookup-status"),
    lookupValues: document.getElementById("lookup-values"),
    lookupStore: document.getElementById("lookup-store"),
    lookupQuery: document.getElementById("lookup-query"),
  };
  const token = document.querySelector('meta[name="csp-inspector-token"]').content;
  const api = new InspectorApi({fetch, token});
  const view = new InspectorView({document});
  const media = new MediaPreviews({document, view, api, state});
  const response = new ResponseView({document, ui, view, media, state});
  const preview = new RequestPreview({ui, state, view, showResponseExample: response.showExample});
  const draft = new RequestDraft({state, ui, onChange: () => {
    if (state.fileDraft) files.openFiles({fileDraft: state.fileDraft, fileIndex: state.fileIndex});
    editor.showSearchOptions();
    preview.updateRequestPreview();
  }});
  const lookups = new ValueLookups({document, ui, view, state, draft, api});
  const editor = new RequestEditor({state, ui, preview, lookups, draft});
  const files = new FileEditor({document, state, ui, preview, view, editor, api, lookups, draft});
  const methods = new MethodNavigation({document, ui, state, view, editor, preview, files, lookups, api, draft});
  const exchange = new RequestExchange({document, ui, state, files, preview, view, api, response, media, methods, draft});
  return {state, ui, api, view, response, media, preview, editor, files, draft, lookups, methods, exchange};
}
