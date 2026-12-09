export class RequestState {
  constructor(filenames) {
    this.filenames = Object.freeze(filenames);
  }

  fileDraft = null;
  fileIndex = 0;
  maxFileBytes = 0;
  uploading = false;
  preparing = false;
  exampleGeneration = 0;
  exchanging = false;
  selected;
  writeMethods = new Set();
  replayableMethods = new Set();
  examples = {};
  namedExamples = {};
  previewTypes = {};
  autoPreviewMaxBytes = 0;
  errorNames = {};
  errorActionText = {};
  searchFailures = [];
  parameters = {};
  schemas = {};
  discoveryDocument;
  displayedRequest = null;
  drafts = new Map();
  readableMethods = new Set();
}
