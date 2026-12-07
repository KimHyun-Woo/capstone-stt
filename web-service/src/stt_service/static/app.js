import { initLibrary } from "./library.js";
import { initHealth } from "./common.js";
import { initJobs } from "./jobs.js";
import { initJob } from "./job.js";
import { initSettings } from "./settings.js";

initHealth();
({ library: initLibrary, jobs: initJobs, job: initJob, settings: initSettings }[document.body.dataset.page])?.();
