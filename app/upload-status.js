const uploadActions = new Set();

let uploadPollTimer = null;
let uploadPollGeneration = 0;
let previousQueued = new Set();

function uploadElement(tag, className, text) {
  const element = document.createElement(tag);

  if (className) {
    element.className = className;
  }

  if (text !== undefined) {
    element.textContent = text;
  }

  return element;
}

function elapsedLabel(seconds) {
  const total = Math.max(
    0,
    Number(seconds) || 0
  );

  if (total < 60) {
    return `${total}s`;
  }

  const minutes = Math.floor(total / 60);
  const remaining = total % 60;

  return `${minutes}m ${remaining}s`;
}

function stopUploadMonitoring() {
  clearTimeout(uploadPollTimer);

  uploadPollGeneration++;

  previousQueued = new Set();

  const pending = document.getElementById("pending");

  if (pending) {
    pending.replaceChildren();
  }

  const notice = document.getElementById("uploadNotice");

  if (notice) {
    notice.replaceChildren();
  }
}

function showUploadNotice(message) {
  const area = document.getElementById("uploadNotice");

  area.replaceChildren();

  const notice = uploadElement(
    "div",
    "upload-notice"
  );

  notice.append(
    uploadElement(
      "span",
      "",
      message + " "
    )
  );

  const button = uploadElement(
    "button",
    "",
    "Refresh timeline"
  );

  button.addEventListener("click", () => {
    area.replaceChildren();

    author = "";
    tab = "all";

    refresh();
  });

  notice.append(button);
  area.append(notice);
}

function renderUploadActivity(uploads) {
  const container = document.getElementById("pending");

  container.replaceChildren();

  if (!uploads.length) {
    return;
  }

  const centre = uploadElement(
    "div",
    "upload-centre"
  );

  centre.append(
    uploadElement(
      "h3",
      "",
      "Upload activity"
    )
  );

  for (const upload of uploads) {
    const failed = upload.state === "failed";

    const statusClass = failed
      ? "failed"
      : upload.delayed
        ? "delayed"
        : "";

    const card = uploadElement(
      "div",
      `upload-card ${statusClass}`
    );

    const title = uploadElement(
      "div",
      "upload-title"
    );

    title.append(
      uploadElement(
        "strong",
        "",
        upload.kind === "photos"
          ? "Photo"
          : "Reel"
      )
    );

    const badge = uploadElement(
      "span",
      `upload-badge ${statusClass}`
    );

    if (!failed) {
      badge.append(
        uploadElement(
          "span",
          "upload-spinner"
        )
      );
    }

    badge.append(
      document.createTextNode(
        failed
          ? "Processing failed"
          : upload.delayed
            ? "Taking longer than usual"
            : "Processing"
      )
    );

    title.append(badge);
    card.append(title);

    const description = failed
      ? "We couldn't process this upload. You can retry or remove it."
      : upload.delayed
        ? "Your upload is still being processed. You can continue browsing."
        : "Your media will appear once processing finishes.";

    card.append(
      uploadElement(
        "div",
        "upload-description",
        description
      )
    );

    card.append(
      uploadElement(
        "div",
        "upload-meta",
        `Upload age: ${elapsedLabel(upload.elapsed_seconds)}`
      )
    );

    if (failed && upload.can_retry) {
      const actions = uploadElement(
        "div",
        "upload-actions"
      );

      const retry = uploadElement(
        "button",
        "primary",
        uploadActions.has(upload.id)
          ? "Please wait..."
          : "Retry"
      );

      retry.disabled = uploadActions.has(upload.id);

      retry.addEventListener(
        "click",
        () => handleUploadAction(
          upload,
          "retry"
        )
      );

      const remove = uploadElement(
        "button",
        "remove",
        "Remove"
      );

      remove.disabled = uploadActions.has(upload.id);

      remove.addEventListener(
        "click",
        () => handleUploadAction(
          upload,
          "delete"
        )
      );

      actions.append(retry, remove);

      card.append(actions);
    }

    centre.append(card);
  }

  container.append(centre);
}

async function handleUploadAction(upload, action) {
  if (uploadActions.has(upload.id)) {
    return;
  }

  if (
    action === "delete" &&
    !confirm("Remove this failed upload?")
  ) {
    return;
  }

  uploadActions.add(upload.id);

  const buttons = document.querySelectorAll(
    "#pending button"
  );

  buttons.forEach(button => {
    button.disabled = true;
  });

  try {
    await api(
      `/content/${upload.kind}/${action}`,
      {
        id: upload.id
      }
    );

    $("error").textContent = "";

    if (action === "retry") {
      showUploadNotice(
        "Retry requested."
      );
    }

  } catch (error) {
    fail(error);

  } finally {
    uploadActions.delete(upload.id);

    buttons.forEach(button => {
      button.disabled = false;
    });

    startUploadMonitoring();
  }
}

async function pollUploads(generation) {
  if (generation !== uploadPollGeneration) {
    return;
  }

  if ($("home").hidden) {
    stopUploadMonitoring();
    return;
  }

  if (document.hidden) {
    uploadPollTimer = setTimeout(
      () => pollUploads(generation),
      15000
    );

    return;
  }

  let delay = 15000;

  try {
    const response = await fetch(
      "/v3/uploads/status",
      {
        credentials: "same-origin",
        cache: "no-store"
      }
    );

    if (generation !== uploadPollGeneration) {
      return;
    }

    if (response.status === 401) {
      stopUploadMonitoring();

      $("home").hidden = true;
      $("auth").hidden = false;
      $("account").innerHTML = "";

      return;
    }

    if (response.status === 404) {
      // A V2 pod can receive this request
      // during the weighted canary.

      delay = 5000;
      return;
    }

    if (!response.ok) {
      throw new Error(
        `Status check returned ${response.status}`
      );
    }

    const data = await response.json();

    if (generation !== uploadPollGeneration) {
      return;
    }

    const uploads = data.uploads || [];

    const activeIds = new Set(
      uploads.map(item => item.id)
    );

    const completed = [...previousQueued].some(
      id => !activeIds.has(id)
    );

    if (completed) {
      showUploadNotice(
        "An upload status changed."
      );
    }

    previousQueued = new Set(
      uploads
        .filter(item => item.state === "queued")
        .map(item => item.id)
    );

    renderUploadActivity(uploads);

    delay = data.processing > 0
      ? 5000
      : 30000;

  } catch (error) {
    if (generation !== uploadPollGeneration) {
      return;
    }

    console.warn(
      "Upload status temporarily unavailable",
      error.message
    );

    const area = document.getElementById("pending");

    if (!area.querySelector(".upload-warning")) {
      area.prepend(
        uploadElement(
          "div",
          "upload-warning",
          "Upload status is temporarily unavailable. Your timeline remains available."
        )
      );
    }

    delay = 15000;

  } finally {
    if (generation === uploadPollGeneration) {
      uploadPollTimer = setTimeout(
        () => pollUploads(generation),
        delay
      );
    }
  }
}

function startUploadMonitoring() {
  clearTimeout(uploadPollTimer);

  const generation = ++uploadPollGeneration;

  pollUploads(generation);
}