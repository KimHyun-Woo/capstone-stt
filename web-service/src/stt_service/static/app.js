import { initHealth } from "./common.js";
import { initJobs } from "./jobs.js";
import { initJob } from "./job.js";
import { initSettings } from "./settings.js";

initHealth();
({ jobs: initJobs, job: initJob, settings: initSettings }[document.body.dataset.page])?.();
