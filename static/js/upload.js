// Review page: ask about one payee or incoming amount at a time.
// The summary table holds the real form fields; the steps only fill them in.
// Statement text is untrusted, so it is only ever set with textContent.
(function () {
    const form = document.getElementById("review-form");
    if (!form) return;

    const SKIP = form.dataset.skip;
    const stepsBox = document.getElementById("steps");
    const summary = document.getElementById("summary");
    const steps = Array.from(form.querySelectorAll(".step"));
    const back = form.querySelector(".step-back");
    const next = form.querySelector(".step-next");
    const rest = form.querySelector(".step-rest");
    const progress = form.querySelector(".step-progress");
    const answered = new Set(); // money steps: "" is a real answer
    let current = 0;

    const field = (name, row) => form.elements[name + "-" + row];
    const pence = (value) => Math.round((parseFloat(value) || 0) * 100);
    const pounds = (value) =>
        (value < 0 ? "-£" : "£") +
        (Math.abs(value) / 100).toLocaleString("en-GB", {
            minimumFractionDigits: 2,
            maximumFractionDigits: 2,
        });

    const rowsOf = (step) => step.dataset.rows.split(",");
    const paymentRows = steps
        .filter((step) => step.dataset.kind === "payee")
        .flatMap(rowsOf);
    const moneySelects = Array.from(form.querySelectorAll("select[data-money]"));

    // ---- Links between incoming amounts and expenses ---------------- //

    // The order the server records repayments in: by date, then page order.
    const oldestFirst = () => {
        const day = (select) => field("date", select.dataset.money).value;
        return [...moneySelects].sort((a, b) => day(a).localeCompare(day(b)));
    };

    // Unpaid pence on a linked expense before this incoming amount.
    function outstandingFor(select) {
        const [source, id] = select.value.split(":");
        let total =
            source === "new"
                ? pence(field("amount", id).value)
                : Number(select.selectedOptions[0].dataset.pence);
        for (const other of oldestFirst()) {
            if (other === select) break;
            if (other.value === select.value) {
                total -= pence(field("amount", other.dataset.money).value);
            }
        }
        return Math.max(total, 0);
    }

    function capMessage(select) {
        if (!select.value) return "";
        const received = pence(field("amount", select.dataset.money).value);
        const outstanding = outstandingFor(select);
        if (outstanding === 0) {
            return "That expense is already fully repaid. Choose another.";
        }
        if (received <= outstanding) return "";
        return (
            "Only " + pounds(outstanding) + " of " + pounds(received) +
            " will be recorded, as that is all that is outstanding."
        );
    }

    // An expense that isn't being saved can't be repaid.
    function updateLinks() {
        for (const select of moneySelects) {
            for (const option of select.options) {
                const [source, id] = option.value.split(":");
                if (source !== "new") continue;
                option.disabled = field("choice", id).value === SKIP;
                if (option.disabled && option.selected) {
                    select.value = "";
                    answered.delete(select.dataset.money);
                }
            }
        }
        for (const note of form.querySelectorAll(".row-cap")) {
            const message = capMessage(field("choice", note.dataset.money));
            note.textContent = message;
            note.hidden = !message;
        }
    }

    function updateTotals() {
        let count = 0;
        let paid = 0;
        let repaid = 0;
        let undecided = 0;
        for (const row of paymentRows) {
            const choice = field("choice", row).value;
            if (!choice) undecided += 1;
            if (choice && choice !== SKIP) {
                count += 1;
                paid += pence(field("amount", row).value);
            }
        }
        for (const select of moneySelects) {
            if (!select.value) continue;
            const received = pence(field("amount", select.dataset.money).value);
            repaid += Math.min(received, outstandingFor(select));
        }

        const set = (name, text) => {
            form.querySelector('[data-total="' + name + '"]').textContent = text;
        };
        set("count", String(count));
        set("paid", pounds(paid));
        set("repaid", pounds(repaid));
        set("net", pounds(paid - repaid));

        const note = form.querySelector(".review-undecided");
        note.textContent =
            undecided === 1
                ? "1 payment still needs a category."
                : undecided + " payments still need a category.";
        note.hidden = undecided === 0;
    }

    // ---- Steps ------------------------------------------------------ //

    function refresh(step) {
        updateLinks();
        const choices = step.querySelectorAll(".choice");

        if (step.dataset.kind === "payee") {
            const values = rowsOf(step).map((row) => field("choice", row).value);
            const same = values.every((value) => value === values[0]);
            const split = step.hasAttribute("data-split");

            for (const button of choices) {
                button.setAttribute(
                    "aria-pressed",
                    String(!split && same && button.dataset.value === values[0])
                );
            }
            step.querySelector(".step-choices").hidden = split;
            for (const select of step.querySelectorAll(".step-row-choice")) {
                select.hidden = !split;
                select.value = field("choice", select.dataset.row).value;
            }
            const splitButton = step.querySelector(".step-split");
            if (splitButton) splitButton.hidden = split;
            next.disabled = values.some((value) => !value);
            return;
        }

        const row = step.dataset.row;
        const real = field("choice", row);
        const target = step.querySelector(".step-target");
        // Copy the options so they show which expenses are unavailable.
        target.replaceChildren(
            ...Array.from(real.children, (child) => child.cloneNode(true))
        );
        target.options[0].textContent = "Choose an expense";
        target.value = real.value;

        for (const button of choices) {
            const value = button.dataset.value;
            const option = value && target.querySelector('[value="' + value + '"]');
            button.disabled = Boolean(option && option.disabled);
            button.setAttribute(
                "aria-pressed",
                String(answered.has(row) && value === real.value)
            );
        }

        const message = capMessage(real);
        const note = step.querySelector(".step-cap");
        note.textContent = message;
        note.hidden = !message;
        next.disabled = !answered.has(row);
    }

    function show(index) {
        current = index;
        stepsBox.hidden = false;
        summary.hidden = true;
        steps.forEach((step, i) => (step.hidden = i !== index));

        const step = steps[index];
        const kind = step.dataset.kind;
        const peers = steps.filter((other) => other.dataset.kind === kind);
        progress.textContent =
            (kind === "payee" ? "Payee " : "Money in ") +
            (peers.indexOf(step) + 1) + " of " + peers.length;
        back.disabled = index === 0;
        rest.hidden = kind !== "money";
        refresh(step);
        step.querySelector(".step-title").focus();
    }

    function finish() {
        stepsBox.hidden = true;
        summary.hidden = false;
        updateLinks();
        updateTotals();
    }

    // The focused button is now hidden, so say where the user has got to.
    function finishAndFocus() {
        finish();
        summary.querySelector("h2").focus();
    }

    function advance() {
        if (current + 1 < steps.length) show(current + 1);
        else finishAndFocus();
    }

    for (const step of steps) {
        step.addEventListener("click", (event) => {
            const button = event.target.closest("button");
            if (!button) return;

            if (button.classList.contains("step-split")) {
                step.setAttribute("data-split", "");
                refresh(step);
                return;
            }
            if (!button.classList.contains("choice")) return;

            if (step.dataset.kind === "payee") {
                for (const row of rowsOf(step)) {
                    field("choice", row).value = button.dataset.value;
                }
                advance();
                return;
            }
            field("choice", step.dataset.row).value = button.dataset.value;
            answered.add(step.dataset.row);
            // Stay put if the user needs to read that only part will count.
            if (capMessage(field("choice", step.dataset.row))) refresh(step);
            else advance();
        });

        step.addEventListener("change", (event) => {
            const select = event.target;
            if (select.classList.contains("step-row-choice")) {
                field("choice", select.dataset.row).value = select.value;
            } else if (select.classList.contains("step-target")) {
                const row = step.dataset.row;
                field("choice", row).value = select.value;
                if (select.value) answered.add(row);
                else answered.delete(row);
            }
            refresh(step);
        });
    }

    back.addEventListener("click", () => show(current - 1));
    next.addEventListener("click", advance);
    rest.addEventListener("click", () => {
        for (const step of steps.slice(current)) {
            const row = step.dataset.row;
            if (!answered.has(row)) field("choice", row).value = "";
            answered.add(row);
        }
        finishAndFocus();
    });

    const reviewBack = form.querySelector(".review-back");
    reviewBack.addEventListener("click", () => show(steps.length - 1));

    summary.addEventListener("input", () => {
        updateLinks();
        updateTotals();
    });

    form.addEventListener("submit", (event) => {
        const button = event.submitter;
        if (!button || button.value === "swap") return;
        // After the form data is collected, so a second click does nothing.
        setTimeout(() => (button.disabled = true), 0);
    });

    form.querySelector(".review-totals").hidden = false;
    reviewBack.hidden = steps.length === 0;

    if (form.dataset.start === "summary" || steps.length === 0) {
        for (const step of steps) {
            if (step.dataset.kind === "money") answered.add(step.dataset.row);
        }
        finish();
    } else {
        show(0);
    }
})();
