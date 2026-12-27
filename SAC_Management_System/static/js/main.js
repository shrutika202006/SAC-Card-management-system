document.addEventListener("DOMContentLoaded", () => {
    // Phones show each table row as a card; every cell is labelled with its column name.
    document.querySelectorAll("table.admin-table").forEach(table => {
        const headings = Array.from(table.querySelectorAll("thead th")).map(th => th.textContent.trim());
        table.querySelectorAll("tbody tr").forEach(row => {
            let column = 0;
            Array.from(row.children).forEach(cell => {
                const span = Number(cell.getAttribute("colspan") || 1);
                if (span === 1 && headings[column] && !cell.hasAttribute("data-label")) {
                    cell.setAttribute("data-label", headings[column]);
                }
                column += span;
            });
        });
    });

    const facultyClasses = {
        "Home Science": ["FY Home Science", "SY Home Science", "TY Home Science"],
        "B.A.": ["FYBA", "SYBA", "TYBA"],
        "B.Com.": ["FYBCom", "SYBCom", "TYBCom"],
        "BCA": ["FYBCA", "SYBCA", "TYBCA"],
        "BCS / B.Sc. Computer Science": ["FYBCS", "SYBCS", "TYBCS", "Fourth Year BCS"],
        "B.Sc.": ["FYBSc", "SYBSc", "TYBSc"],
        "B.Voc.": ["FYBVoc", "SYBVoc", "TYBVoc"]
    };
    const facultySelect = document.querySelector("#faculty");
    const classSelect = document.querySelector("#class_name");
    const specRow = document.querySelector("[data-bsc-specialisation-row]");
    const specSelect = document.querySelector("#specialisation");
    const updateSpecialisationVisibility = (clearWhenHidden = false) => {
        if (!specRow || !specSelect || !facultySelect) {
            return;
        }
        const isBsc = facultySelect.value === "B.Sc.";
        specRow.hidden = !isBsc;
        specSelect.disabled = !isBsc;
        specSelect.required = isBsc && specSelect.dataset.hasEnabled === "true";
        if (isBsc) {
            const current = specSelect.dataset.currentSpecialisation || specSelect.value;
            if (current) {
                specSelect.value = current;
            }
        } else if (clearWhenHidden) {
            specSelect.value = "";
            specSelect.dataset.currentSpecialisation = "";
        }
    };
    if (facultySelect && classSelect) {
        const updateClasses = () => {
            const current = classSelect.dataset.currentClass || classSelect.value;
            classSelect.replaceChildren();
            const placeholder = document.createElement("option");
            placeholder.value = "";
            placeholder.textContent = "Choose class";
            classSelect.appendChild(placeholder);
            (facultyClasses[facultySelect.value] || []).forEach(value => {
                const option = document.createElement("option");
                option.value = value;
                option.textContent = value;
                option.selected = value === current;
                classSelect.appendChild(option);
            });
        };
        facultySelect.addEventListener("change", () => {
            classSelect.dataset.currentClass = "";
            updateClasses();
            updateSpecialisationVisibility(true);
            classSelect.dispatchEvent(new Event("change"));
        });
        specSelect?.addEventListener("change", () => {
            specSelect.dataset.currentSpecialisation = specSelect.value;
        });
        updateClasses();
        updateSpecialisationVisibility(false);
    } else if (specRow && specSelect && facultySelect) {
        facultySelect.addEventListener("change", () => updateSpecialisationVisibility(true));
        updateSpecialisationVisibility(false);
    }

    // Semester dropdown: only the two semesters of the chosen year (FY: I-II, SY: III-IV ...).
    const rebuildSemesters = (semesterSelect, className) => {
        let map = {};
        try {
            map = JSON.parse(semesterSelect.dataset.classSemesters || "{}");
        } catch (error) {
            return;
        }
        const current = semesterSelect.value || semesterSelect.dataset.currentSemester || "";
        const options = map[className] || [];
        semesterSelect.replaceChildren();
        const placeholder = document.createElement("option");
        placeholder.value = "";
        placeholder.textContent = className ? "Choose semester" : "Choose class first";
        semesterSelect.appendChild(placeholder);
        options.forEach(([value, label]) => {
            const option = document.createElement("option");
            option.value = value;
            option.textContent = label;
            option.selected = value === current;
            semesterSelect.appendChild(option);
        });
    };
    const semesterSelect = document.querySelector("#semester[data-class-semesters]");
    if (semesterSelect && classSelect && !semesterSelect.hasAttribute("data-student-semesters")) {
        classSelect.addEventListener("change", () => {
            semesterSelect.dataset.currentSemester = "";
            rebuildSemesters(semesterSelect, classSelect.value);
            semesterSelect.dispatchEvent(new Event("change"));
        });
        rebuildSemesters(semesterSelect, classSelect.value);
    }
    const studentSelect = document.querySelector("#student_id");
    const studentSemesters = document.querySelector("[data-student-semesters]");
    if (studentSelect && studentSemesters) {
        const syncStudentSemesters = () => {
            const option = studentSelect.selectedOptions[0];
            if (option && option.dataset.class) {
                rebuildSemesters(studentSemesters, option.dataset.class);
            }
        };
        studentSelect.addEventListener("change", syncStudentSemesters);
        syncStudentSemesters();
    }

    // Category-wise MahaDBT scholarship dropdown.
    const scholarshipField = document.querySelector("[data-scholarship-field]");
    if (scholarshipField) {
        const form = scholarshipField.closest("form");
        const schemeSelect = scholarshipField.querySelector("#scholarship_scheme");
        const otherLabel = scholarshipField.querySelector("[data-scholarship-other]");
        const otherInput = scholarshipField.querySelector("#scholarship_other");
        const description = scholarshipField.querySelector("[data-scheme-description]");
        const categorySelect = form.querySelector("#category");
        const appliedSelect = form.querySelector("#scholarship_applied");
        let categoryKeys = {};
        try {
            categoryKeys = JSON.parse(scholarshipField.querySelector("[data-category-keys]").textContent);
        } catch (error) {
            categoryKeys = {};
        }
        const filterSchemes = () => {
            const key = categoryKeys[categorySelect ? categorySelect.value : ""] || "";
            schemeSelect.querySelectorAll("option[data-categories]").forEach(option => {
                const allowed = option.dataset.categories.split(",");
                const visible = allowed.includes("ALL") || (key && allowed.includes(key));
                option.hidden = !visible;
                option.disabled = !visible;
                if (!visible && option.selected) {
                    schemeSelect.value = "";
                }
            });
            schemeSelect.querySelectorAll("optgroup").forEach(group => {
                group.hidden = !Array.from(group.children).some(option => !option.hidden);
            });
        };
        const updateScholarship = () => {
            const notApplied = appliedSelect && appliedSelect.value === "No";
            if (notApplied) {
                schemeSelect.value = "na";
            }
            schemeSelect.disabled = notApplied;
            const isOther = schemeSelect.value === "other" && !notApplied;
            otherLabel.hidden = !isOther;
            otherInput.required = isOther;
            const selected = schemeSelect.selectedOptions[0];
            description.textContent = selected && selected.title ? selected.title : "";
        };
        categorySelect?.addEventListener("change", () => { filterSchemes(); updateScholarship(); });
        appliedSelect?.addEventListener("change", updateScholarship);
        schemeSelect.addEventListener("change", updateScholarship);
        form.addEventListener("submit", () => { schemeSelect.disabled = false; });
        filterSchemes();
        updateScholarship();
    }

    // NSS / NCC / Earn & Learn / Clubs: "None" clears the others; "Other" asks for a name.
    const activities = document.querySelector("[data-activities]");
    if (activities) {
        const noneBox = activities.querySelector("[data-activity-none]");
        const otherBox = activities.querySelector("[data-activity-other]");
        const otherField = activities.querySelector("[data-activities-other-field]");
        const otherInput = otherField.querySelector("input");
        const boxes = activities.querySelectorAll('input[type="checkbox"]');
        const update = changed => {
            if (changed === noneBox && noneBox.checked) {
                boxes.forEach(box => { if (box !== noneBox) box.checked = false; });
            } else if (changed && changed !== noneBox && changed.checked) {
                noneBox.checked = false;
            }
            otherField.hidden = !otherBox.checked;
            otherInput.required = otherBox.checked;
        };
        boxes.forEach(box => box.addEventListener("change", () => update(box)));
        update(null);
    }

    // Hostel name / rector are only needed for ADT or private hostel students.
    const hostelSelect = document.querySelector("#hostel_type");
    if (hostelSelect) {
        const details = document.querySelectorAll("[data-hostel-detail]");
        const updateHostel = () => {
            const living = hostelSelect.value && hostelSelect.value !== "Up Down";
            details.forEach(detail => { detail.hidden = !living; });
        };
        hostelSelect.addEventListener("change", updateHostel);
        updateHostel();
    }
    const gradeConverter = document.querySelector("[data-grade-converter]");
    if (gradeConverter) {
        const modeInputs = gradeConverter.querySelectorAll('[name="conversion_type"]');
        const conversionInputs = gradeConverter.querySelectorAll("[data-converter-input]");
        const percentageInput = gradeConverter.querySelector('[name="percentage"]');
        const legacyGradeInput = gradeConverter.querySelector('[name="cgpa_sgpa"]');
        const convertButton = gradeConverter.querySelector("[data-convert-grade]");
        const resultHeading = gradeConverter.querySelector("[data-converter-result-heading]");
        const result = gradeConverter.querySelector("[data-converter-result]");
        const modeError = gradeConverter.querySelector("[data-conversion-mode-error]");

        const selectedMode = () => {
            const selected = gradeConverter.querySelector('[name="conversion_type"]:checked');
            return selected ? selected.value : "";
        };
        const clearInputError = input => {
            input.setCustomValidity("");
            input.removeAttribute("aria-invalid");
            input.classList.remove("field-invalid");
            const error = input.parentElement.querySelector("[data-converter-error]");
            if (error) {
                error.textContent = "";
                error.hidden = true;
            }
        };
        const updateMode = clearErrors => {
            const mode = selectedMode();
            conversionInputs.forEach(panel => {
                panel.hidden = panel.dataset.converterInput !== mode;
            });
            if (mode) {
                modeError.textContent = "";
                modeError.hidden = true;
            }
            resultHeading.textContent = mode
                ? `${mode.toUpperCase()} to Percentage Result`
                : "Select SGPA or CGPA";
            result.textContent = mode
                ? `Enter ${mode.toUpperCase()} and click Convert.`
                : "Choose a conversion type to begin.";
            if (clearErrors) {
                conversionInputs.forEach(panel => {
                    const input = panel.querySelector("input");
                    if (input) {
                        clearInputError(input);
                    }
                });
            }
        };

        modeInputs.forEach(input => {
            input.addEventListener("change", () => updateMode(true));
        });
        conversionInputs.forEach(panel => {
            const input = panel.querySelector("input");
            if (input) {
                input.addEventListener("input", () => clearInputError(input));
            }
        });
        convertButton.addEventListener("click", () => {
            const mode = selectedMode();
            if (!mode) {
                resultHeading.textContent = "Select SGPA or CGPA";
                result.textContent = "Choose SGPA or CGPA before converting.";
                modeError.textContent = "Select SGPA or CGPA before converting.";
                modeError.hidden = false;
                return;
            }

            const input = gradeConverter.querySelector(`#${mode}`);
            const error = input.parentElement.querySelector("[data-converter-error]");
            const value = input.value.trim();
            const grade = Number(value);
            let message = "";
            if (!value) {
                message = `Enter an ${mode.toUpperCase()} value.`;
            } else if (!Number.isFinite(grade) || grade < 4 || grade > 10) {
                message = `Enter a valid ${mode.toUpperCase()} between 4.00 and 10.00.`;
            }

            if (message) {
                error.textContent = message;
                error.hidden = false;
                input.setAttribute("aria-invalid", "true");
                input.setCustomValidity(message);
                result.textContent = `${mode.toUpperCase()} percentage was not calculated.`;
                input.focus();
                return;
            }

            clearInputError(input);
            const percentage = Math.max(0, Math.min(100, (grade - 0.75) * 10));
            percentageInput.value = percentage.toFixed(2);
            legacyGradeInput.value = value;
            resultHeading.textContent = `${mode.toUpperCase()} to Percentage Result`;
            result.textContent = `${percentage.toFixed(2)}%`;
        });

        updateMode(false);
    }
    const photoSlider = document.querySelector("[data-photo-slider]");
    if (photoSlider) {
        const slides = Array.from(photoSlider.querySelectorAll("[data-slide]"));
        const dots = Array.from(photoSlider.querySelectorAll("[data-slide-to]"));
        const previousButton = photoSlider.querySelector("[data-slide-previous]");
        const nextButton = photoSlider.querySelector("[data-slide-next]");
        const status = photoSlider.querySelector("[data-slide-status]");
        const prefersReducedMotion = window.matchMedia(
            "(prefers-reduced-motion: reduce)"
        ).matches;
        let currentIndex = Math.max(
            0,
            slides.findIndex(slide => slide.classList.contains("is-active"))
        );
        let slideshowTimer = 0;

        const showSlide = (index, announce = false) => {
            currentIndex = (index + slides.length) % slides.length;
            slides.forEach((slide, slideIndex) => {
                const isActive = slideIndex === currentIndex;
                slide.classList.toggle("is-active", isActive);
                slide.setAttribute("aria-hidden", String(!isActive));
                slide.setAttribute(
                    "aria-label",
                    `${slideIndex + 1} of ${slides.length}: ${slide.dataset.caption}`
                );
            });
            dots.forEach((dot, dotIndex) => {
                const isCurrent = dotIndex === currentIndex;
                dot.classList.toggle("is-current", isCurrent);
                if (isCurrent) {
                    dot.setAttribute("aria-current", "true");
                } else {
                    dot.removeAttribute("aria-current");
                }
            });
            if (announce && status) {
                status.textContent =
                    `Campus photo ${currentIndex + 1} of ${slides.length}: ` +
                    slides[currentIndex].dataset.caption;
            }
        };
        const pauseSlideshow = () => {
            window.clearInterval(slideshowTimer);
            slideshowTimer = 0;
        };
        const startSlideshow = () => {
            if (
                prefersReducedMotion ||
                slideshowTimer ||
                document.hidden ||
                photoSlider.matches(":hover") ||
                photoSlider.matches(":focus-within") ||
                slides.length < 2
            ) {
                return;
            }
            slideshowTimer = window.setInterval(() => {
                showSlide(currentIndex + 1);
            }, 4000);
        };
        const showManually = index => {
            showSlide(index, true);
            pauseSlideshow();
            startSlideshow();
        };

        previousButton.addEventListener("click", () => {
            showManually(currentIndex - 1);
        });
        nextButton.addEventListener("click", () => {
            showManually(currentIndex + 1);
        });
        dots.forEach(dot => {
            dot.addEventListener("click", () => {
                showManually(Number(dot.dataset.slideTo));
            });
        });
        photoSlider.addEventListener("mouseenter", pauseSlideshow);
        photoSlider.addEventListener("mouseleave", startSlideshow);
        photoSlider.addEventListener("focusin", pauseSlideshow);
        photoSlider.addEventListener("focusout", event => {
            if (!photoSlider.contains(event.relatedTarget)) {
                startSlideshow();
            }
        });
        document.addEventListener("visibilitychange", () => {
            if (document.hidden) {
                pauseSlideshow();
            } else {
                startSlideshow();
            }
        });
        showSlide(currentIndex);
        startSlideshow();
    }
    const toggle = document.querySelector(".menu-toggle");
    const nav = document.querySelector(".nav");

    if (toggle && nav) {
        toggle.addEventListener("click", () => {
            const isOpen = nav.classList.toggle("open");
            toggle.setAttribute("aria-expanded", String(isOpen));
            toggle.setAttribute("aria-label", isOpen ? "Close navigation" : "Open navigation");
        });
        nav.querySelectorAll("a").forEach(link => {
            link.addEventListener("click", () => {
                if (nav.classList.contains("open")) {
                    nav.classList.remove("open");
                    toggle.setAttribute("aria-expanded", "false");
                    toggle.setAttribute("aria-label", "Open navigation");
                }
            });
        });
    }

    document.querySelectorAll(".alert").forEach(message => {
        const isUrgent = message.classList.contains("error") ||
            message.classList.contains("warning");
        message.setAttribute("role", isUrgent ? "alert" : "status");
        message.setAttribute("aria-live", isUrgent ? "assertive" : "polite");

        const closeButton = document.createElement("button");
        closeButton.type = "button";
        closeButton.className = "toast-close";
        closeButton.setAttribute("aria-label", "Dismiss notification");
        closeButton.textContent = "×";
        message.appendChild(closeButton);

        let dismissTimer = 0;
        const dismiss = () => {
            window.clearTimeout(dismissTimer);
            message.classList.add("is-dismissing");
            window.setTimeout(() => message.remove(), 220);
        };
        const scheduleDismiss = () => {
            if (
                !message.classList.contains("success") &&
                !message.classList.contains("info")
            ) {
                return;
            }
            window.clearTimeout(dismissTimer);
            dismissTimer = window.setTimeout(dismiss, 6500);
        };
        closeButton.addEventListener("click", dismiss);
        message.addEventListener("mouseenter", () => {
            window.clearTimeout(dismissTimer);
        });
        message.addEventListener("mouseleave", scheduleDismiss);
        message.addEventListener("focusin", () => {
            window.clearTimeout(dismissTimer);
        });
        message.addEventListener("focusout", event => {
            if (!message.contains(event.relatedTarget)) {
                scheduleDismiss();
            }
        });
        scheduleDismiss();
    });

    document.querySelectorAll("[data-loading-link]").forEach(link => {
        link.addEventListener("click", () => {
            if (link.classList.contains("is-loading")) {
                return;
            }
            link.classList.add("is-loading");
            link.setAttribute("aria-busy", "true");
            window.setTimeout(() => {
                link.classList.remove("is-loading");
                link.removeAttribute("aria-busy");
            }, 15000);
        });
    });

    const scrollToTop = document.querySelector(".scroll-to-top");
    if (scrollToTop) {
        const updateScrollButton = () => {
            scrollToTop.classList.toggle("visible", window.scrollY > 420);
        };
        window.addEventListener("scroll", updateScrollButton, { passive: true });
        updateScrollButton();
        scrollToTop.addEventListener("click", () => {
            window.scrollTo({
                top: 0,
                behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches
                    ? "auto"
                    : "smooth"
            });
        });
    }

    const homeNav = document.querySelector("[data-home-nav]");
    if (homeNav) {
        const sectionLinks = Array.from(
            homeNav.querySelectorAll("[data-section-link]")
        );
        const sections = Array.from(
            document.querySelectorAll("[data-scroll-section]")
        );
        let pendingScrollUpdate = false;
        const updateNavOnScroll = () => {
            if (pendingScrollUpdate) {
                return;
            }
            pendingScrollUpdate = true;
            window.requestAnimationFrame(() => {
                homeNav.classList.toggle("is-scrolled", window.scrollY > 24);
                pendingScrollUpdate = false;
            });
        };
        window.addEventListener("scroll", updateNavOnScroll, { passive: true });
        updateNavOnScroll();

        if (sections.length && "IntersectionObserver" in window) {
            const activeSections = new Set();
            const updateActiveLink = () => {
                const referenceY = window.innerHeight * 0.3;
                const candidates = activeSections.size
                    ? Array.from(activeSections)
                    : sections;
                const activeSection = candidates.sort(
                    (left, right) =>
                        Math.abs(left.getBoundingClientRect().top - referenceY) -
                        Math.abs(right.getBoundingClientRect().top - referenceY)
                )[0];
                const activeLinkId = activeSection.id === "portal-features"
                    ? "about-sac"
                    : activeSection.id;
                sectionLinks.forEach(link => {
                    const isActive = link.dataset.sectionLink === activeLinkId;
                    link.classList.toggle("active", isActive);
                    if (isActive) {
                        link.setAttribute("aria-current", "page");
                    } else {
                        link.removeAttribute("aria-current");
                    }
                });
            };
            const sectionObserver = new IntersectionObserver(entries => {
                entries.forEach(entry => {
                    if (entry.isIntersecting) {
                        activeSections.add(entry.target);
                    } else {
                        activeSections.delete(entry.target);
                    }
                });
                updateActiveLink();
            }, { rootMargin: "-30% 0px -60% 0px", threshold: 0 });
            sections.forEach(section => sectionObserver.observe(section));
        }
    }

    const counters = document.querySelectorAll("[data-count-up], .stat-value");
    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const revealElements = document.querySelectorAll("[data-reveal]");
    if (revealElements.length && !reducedMotion && "IntersectionObserver" in window) {
        document.documentElement.classList.add("has-scroll-reveal");
        const revealObserver = new IntersectionObserver((entries, observer) => {
            entries.forEach(entry => {
                if (!entry.isIntersecting) {
                    return;
                }
                entry.target.classList.add("is-visible");
                observer.unobserve(entry.target);
            });
        }, { threshold: 0.12, rootMargin: "0px 0px -32px 0px" });
        revealElements.forEach(element => revealObserver.observe(element));
    }

    if (counters.length && !reducedMotion && "IntersectionObserver" in window) {
        const counterObserver = new IntersectionObserver(entries => {
            entries.forEach(entry => {
                if (!entry.isIntersecting) {
                    return;
                }
                const element = entry.target;
                const rawTarget = element.dataset.countUp || element.textContent.trim();
                const target = Number(rawTarget.replace(/,/g, ""));
                if (!Number.isFinite(target)) {
                    counterObserver.unobserve(element);
                    return;
                }
                const startTime = performance.now();
                const duration = 850;
                const formatter = new Intl.NumberFormat();
                const animate = now => {
                    const progress = Math.min((now - startTime) / duration, 1);
                    const eased = 1 - Math.pow(1 - progress, 3);
                    element.textContent = formatter.format(Math.round(target * eased));
                    if (progress < 1) {
                        window.requestAnimationFrame(animate);
                    } else {
                        element.textContent = formatter.format(target);
                    }
                };
                window.requestAnimationFrame(animate);
                counterObserver.unobserve(element);
            });
        }, { threshold: 0.35 });
        counters.forEach(counter => counterObserver.observe(counter));
    }

    const registrationForm = document.querySelector(".registration-form");
    if (registrationForm) {
        const password = registrationForm.querySelector('[name="password"]');
        const confirmation = registrationForm.querySelector('[name="confirm_password"]');
        const validateConfirmation = () => {
            confirmation.setCustomValidity(
                password.value === confirmation.value ? "" : "The passwords do not match."
            );
        };
        password.addEventListener("input", validateConfirmation);
        confirmation.addEventListener("input", validateConfirmation);
    }

    document.querySelectorAll("form").forEach(form => {
        form.querySelectorAll("[required], [data-required-if]").forEach(input => {
            const clearMessage = () => {
                input.setCustomValidity("");
                if (input.checkValidity()) {
                    input.classList.remove("field-invalid");
                    input.removeAttribute("aria-invalid");
                }
            };
            input.addEventListener("invalid", () => {
                input.setCustomValidity(
                    input.dataset.requiredMessage || "Please complete this required field."
                );
                input.classList.add("field-invalid");
                input.setAttribute("aria-invalid", "true");
            });
            input.addEventListener("input", clearMessage);
            input.addEventListener("change", clearMessage);
        });

        form.querySelectorAll("[data-required-if]").forEach(input => {
            const [controllerName, expectedValue] = input.dataset.requiredIf.split("=");
            const controller = form.elements[controllerName];
            if (!controller) {
                return;
            }
            const updateRequired = () => {
                input.required = controller.value === expectedValue;
                if (!input.required) {
                    input.setCustomValidity("");
                    input.classList.remove("field-invalid");
                    input.removeAttribute("aria-invalid");
                }
            };
            controller.addEventListener("change", updateRequired);
            updateRequired();
        });
    });

    document.querySelectorAll("[data-toggle-password]").forEach(button => {
        const input = document.getElementById(button.dataset.togglePassword);
        if (!input) {
            return;
        }
        button.addEventListener("click", () => {
            const showPassword = input.type === "password";
            input.type = showPassword ? "text" : "password";
            button.textContent = showPassword ? "Hide" : "Show";
            button.setAttribute("aria-pressed", String(showPassword));
        });
    });

    document.querySelectorAll("form[data-confirm]").forEach(form => {
        form.addEventListener("submit", event => {
            if (!window.confirm(form.dataset.confirm)) {
                event.preventDefault();
                event.stopImmediatePropagation();
            }
        });
    });

    document.querySelectorAll("[data-deletion-reason]").forEach(select => {
        const note = select.form.querySelector("[data-deletion-note]");
        const noteWrapper = note ? note.closest(".other-deletion-note") : null;
        if (!note || !noteWrapper) {
            return;
        }
        const updateOtherReason = () => {
            const isOther = select.value === "Other";
            noteWrapper.hidden = !isOther;
            note.required = isOther;
        };
        select.addEventListener("change", updateOtherReason);
        updateOtherReason();
    });

    document.querySelectorAll(".upload-card").forEach(card => {
        const input = card.querySelector('input[type="file"]');
        const preview = card.querySelector(".image-preview");
        const removeCheckbox = card.querySelector('input[type="checkbox"]');
        const clearButton = card.querySelector("[data-clear-upload]");
        const savedImage = preview ? preview.querySelector("img") : null;
        const savedSrc = savedImage ? savedImage.src : "";
        const savedAlt = savedImage ? savedImage.alt : "";
        let objectUrl = "";

        if (!input || !preview) {
            return;
        }

        const renderSavedOrPlaceholder = () => {
            preview.replaceChildren();
            if (savedSrc && !(removeCheckbox && removeCheckbox.checked)) {
                const image = document.createElement("img");
                image.src = savedSrc;
                image.alt = savedAlt;
                preview.appendChild(image);
            } else {
                const placeholder = document.createElement("span");
                placeholder.className = "upload-placeholder";
                placeholder.textContent = "No image selected";
                preview.appendChild(placeholder);
            }
        };

        const clearObjectUrl = () => {
            if (objectUrl) {
                URL.revokeObjectURL(objectUrl);
                objectUrl = "";
            }
        };

        const showPreview = file => {
            clearObjectUrl();
            objectUrl = URL.createObjectURL(file);
            if (removeCheckbox) {
                removeCheckbox.checked = false;
            }
            const image = document.createElement("img");
            image.src = objectUrl;
            image.alt = input.name === "student_photo" ? "Student photo preview" : "Student signature preview";
            preview.replaceChildren(image);
        };

        const rejectFile = message => {
            input.value = "";
            input.setCustomValidity(message);
            input.reportValidity();
            input.setCustomValidity("");
            const note = document.createElement("span");
            note.className = "upload-placeholder upload-error";
            note.textContent = message;
            preview.replaceChildren(note);
        };

        // Phone cameras produce large, rotated photos (sometimes without a file
        // extension). Re-encode them in the browser to an upright JPEG of a
        // sensible size before the form is submitted.
        const shrinkImage = async file => {
            const maxSide = input.name === "student_signature" ? 1000 : 1400;
            let bitmap;
            try {
                bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
            } catch (error) {
                bitmap = await new Promise((resolve, reject) => {
                    const url = URL.createObjectURL(file);
                    const img = new Image();
                    img.onload = () => { URL.revokeObjectURL(url); resolve(img); };
                    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error("decode")); };
                    img.src = url;
                });
            }
            const width = bitmap.width || bitmap.naturalWidth;
            const height = bitmap.height || bitmap.naturalHeight;
            const scale = Math.min(1, maxSide / Math.max(width, height));
            const canvas = document.createElement("canvas");
            canvas.width = Math.round(width * scale);
            canvas.height = Math.round(height * scale);
            const context = canvas.getContext("2d");
            context.fillStyle = "#ffffff";
            context.fillRect(0, 0, canvas.width, canvas.height);
            context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
            const blob = await new Promise(resolve => canvas.toBlob(resolve, "image/jpeg", 0.88));
            if (!blob) {
                throw new Error("encode");
            }
            const baseName = (file.name || "photo").replace(/\.[^.]+$/, "") || "photo";
            return new File([blob], `${baseName}.jpg`, { type: "image/jpeg", lastModified: Date.now() });
        };

        input.addEventListener("change", async () => {
            const file = input.files[0];
            if (!file) {
                renderSavedOrPlaceholder();
                return;
            }
            const name = (file.name || "").toLowerCase();
            const isHeic = /heic|heif/.test(file.type) || /\.(heic|heif)$/.test(name);
            if (file.type && !file.type.startsWith("image/") && !isHeic) {
                rejectFile("Choose a photo (JPG, PNG or WEBP).");
                return;
            }
            if (file.size > 15 * 1024 * 1024) {
                rejectFile("This photo is larger than 15 MB. Choose a smaller photo.");
                return;
            }

            const placeholder = document.createElement("span");
            placeholder.className = "upload-placeholder";
            placeholder.textContent = "Preparing photo…";
            preview.replaceChildren(placeholder);

            let prepared = file;
            try {
                prepared = await shrinkImage(file);
                if (typeof DataTransfer !== "undefined") {
                    const transfer = new DataTransfer();
                    transfer.items.add(prepared);
                    input.files = transfer.files;
                }
            } catch (error) {
                if (isHeic) {
                    rejectFile("This phone saved the photo in HEIC format, which cannot be uploaded. Choose a JPG photo, or change the camera format to “Most Compatible”.");
                    return;
                }
                prepared = file; // Let the server validate the original file.
            }
            showPreview(prepared);
        });

        if (removeCheckbox) {
            removeCheckbox.addEventListener("change", () => {
                if (removeCheckbox.checked) {
                    input.value = "";
                    clearObjectUrl();
                    renderSavedOrPlaceholder();
                } else {
                    renderSavedOrPlaceholder();
                }
            });
        }

        if (clearButton) {
            clearButton.addEventListener("click", () => {
                input.value = "";
                clearObjectUrl();
                renderSavedOrPlaceholder();
            });
        }
    });

    document.querySelectorAll("form").forEach(form => {
        form.addEventListener("submit", () => {
            const btn = form.querySelector(
                'button[type="submit"], button:not([type])'
            );

            if (btn && !btn.dataset.keepLabel) {
                btn.dataset.keepLabel = "1";
                btn.dataset.original = btn.textContent;
                btn.textContent = "Saving…";
                btn.classList.add("is-submitting");
                btn.setAttribute("aria-busy", "true");
            }
        });
    });

    const statusBadges = document.querySelectorAll("[data-status-url]");
    const refreshStatuses = () => {
        statusBadges.forEach(async badge => {
            badge.setAttribute("aria-busy", "true");
            try {
                const response = await fetch(badge.dataset.statusUrl, {
                    headers: { "Accept": "application/json" }
                });
                if (!response.ok) {
                    throw new Error(`Status request failed: ${response.status}`);
                }
                const status = await response.json();
                badge.textContent = status.label;
                badge.classList.forEach(className => {
                    if (className.startsWith("status-")) {
                        badge.classList.remove(className);
                    }
                });
                badge.classList.add(
                    `status-${status.status.toLowerCase().replace(/\s+/g, "-")}`
                );
                const note = badge.parentElement.querySelector("[data-status-note]");
                if (note) {
                    note.classList.remove("approved-note", "rejected-note");
                    const dateDetails = [];
                    if (status.submitted_at) {
                        dateDetails.push(`Application submitted: ${status.submitted_at}.`);
                    }
                    if (["Submitted", "Under Verification"].includes(status.status)) {
                        note.textContent = [
                            "Your SAC Card Application is Pending Approval.",
                            ...dateDetails
                        ].join(" ");
                    } else if (status.status === "Approved") {
                        if (status.approved_at) {
                            dateDetails.push(`Approved: ${status.approved_at}.`);
                        }
                        note.textContent = [
                            "Your SAC Card is Approved.",
                            ...dateDetails
                        ].join(" ");
                        note.classList.add("approved-note");
                    } else if (status.status === "Rejected") {
                        const reviewer = status.rejected_by ? ` by ${status.rejected_by}` : "";
                        const rejectedAt = status.rejected_at ? ` on ${status.rejected_at}` : "";
                        note.textContent = [
                            `Rejected${rejectedAt}${reviewer}.`,
                            status.remarks || "Please review your application.",
                            "Correct and resubmit your application.",
                            ...dateDetails
                        ].join(" ");
                        note.classList.add("rejected-note");
                    } else if (status.status === "Correction Required") {
                        note.textContent = [
                            status.remarks || "Corrections are required.",
                            "Update and resubmit your application.",
                            ...dateDetails
                        ].join(" ");
                        note.classList.add("rejected-note");
                    }
                }
                const row = badge.closest("tr");
                const actions = row && row.querySelector("[data-download-url]");
                if (actions && status.status === "Approved" &&
                    !actions.querySelector("[data-approved-card]")) {
                    const downloadLink = document.createElement("a");
                    downloadLink.href = actions.dataset.downloadUrl;
                    downloadLink.dataset.approvedCard = "";
                    downloadLink.textContent = "Download / Print";
                    actions.appendChild(downloadLink);
                } else if (actions && status.status !== "Approved") {
                    const downloadLink = actions.querySelector("[data-approved-card]");
                    if (downloadLink) {
                        downloadLink.remove();
                    }
                }
            } catch (error) {
                console.warn("Could not refresh SAC application status.", error);
            } finally {
                badge.removeAttribute("aria-busy");
            }
        });
    };

    if (statusBadges.length) {
        refreshStatuses();
        window.setInterval(refreshStatuses, 30000);
    }
    const bulkForm = document.querySelector("[data-bulk-form]");
    if (bulkForm) {
        const rowBoxes = Array.from(document.querySelectorAll("[data-select-row]"));
        const selectAll = document.querySelector("[data-select-all]");
        const countLabel = bulkForm.querySelector("[data-bulk-count]");
        const actionButtons = bulkForm.querySelectorAll("[data-bulk-action]");
        const confirmDelete = bulkForm.querySelector("[data-confirm-delete]");
        const syncBulkState = () => {
            const selected = rowBoxes.filter(box => box.checked).length;
            countLabel.textContent = selected
                ? `${selected} card${selected === 1 ? "" : "s"} selected`
                : "No cards selected";
            actionButtons.forEach(button => { button.disabled = selected === 0; });
            bulkForm.classList.toggle("has-selection", selected > 0);
            if (selectAll) {
                selectAll.checked = selected > 0 && selected === rowBoxes.length;
                selectAll.indeterminate = selected > 0 && selected < rowBoxes.length;
            }
        };
        rowBoxes.forEach(box => box.addEventListener("change", syncBulkState));
        if (selectAll) {
            selectAll.disabled = rowBoxes.length === 0;
            selectAll.addEventListener("change", () => {
                rowBoxes.forEach(box => { box.checked = selectAll.checked; });
                syncBulkState();
            });
        }
        actionButtons.forEach(button => {
            button.addEventListener("click", event => {
                const message = button.dataset.confirmMessage;
                if (message && !window.confirm(message)) {
                    event.preventDefault();
                    return;
                }
                if (confirmDelete) {
                    confirmDelete.value = button.value === "delete" ? "yes" : "";
                }
            });
        });
        syncBulkState();
    }

    const resendButton = document.querySelector("[data-resend-wait]");
    if (resendButton) {
        let wait = Number(resendButton.dataset.resendWait) || 0;
        const tick = () => {
            if (wait <= 0) {
                resendButton.disabled = false;
                resendButton.textContent = "Resend OTP";
                return;
            }
            const counter = resendButton.querySelector("[data-resend-count]");
            if (counter) {
                counter.textContent = String(wait);
            }
            wait -= 1;
            window.setTimeout(tick, 1000);
        };
        tick();
    }

    const syllabusPreview = document.querySelector("[data-syllabus-preview]");
    if (syllabusPreview) {
        const form = syllabusPreview.closest("form");
        const field = name => form.querySelector(`[name="${name}"]`);
        const escapeHtml = value => String(value ?? "").replace(/[&<>"']/g, ch => (
            { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]
        ));
        const line = subject => `<li>${escapeHtml(subject.name)}${subject.course_code ? ` <code>${escapeHtml(subject.course_code)}</code>` : ""}${subject.credits ? ` · ${escapeHtml(subject.credits)} cr` : ""}</li>`;
        const refresh = async () => {
            const params = new URLSearchParams({
                faculty: field("faculty")?.value || "",
                class_name: field("class_name")?.value || "",
                semester: field("semester")?.value || "",
                academic_year: field("academic_year")?.value || "",
                specialisation: field("specialisation")?.value || "",
            });
            if (!params.get("class_name") || !params.get("semester") || !params.get("academic_year")) {
                syllabusPreview.hidden = true;
                return;
            }
            try {
                const response = await fetch(`${syllabusPreview.dataset.url}?${params}`, { headers: { Accept: "application/json" } });
                const data = await response.json();
                syllabusPreview.hidden = false;
                if (data.status === "class") {
                    syllabusPreview.innerHTML = `<h4>Subjects set by your class teacher</h4><ul>${data.subjects.map(line).join("")}</ul><p class="muted">These subjects are added to your SAC card automatically.</p>`;
                    return;
                }
                if (data.status !== "published") {
                    syllabusPreview.innerHTML = `<p class="pending"><strong>Pending Syllabus Verification</strong> — the official subjects for this class and semester are not published yet. You can still create the card.</p>`;
                    return;
                }
                const groups = data.groups.map(group => `<h4>${escapeHtml(group.title)} (choose ${group.choose})</h4><ul>${group.options.map(option => `<li><strong>${escapeHtml(option.label)}</strong>${option.subjects.length > 1 ? `<ul>${option.subjects.map(line).join("")}</ul>` : (option.subjects[0].course_code ? ` <code>${escapeHtml(option.subjects[0].course_code)}</code>` : "")}</li>`).join("")}</ul>`).join("");
                syllabusPreview.innerHTML = `<h4>Subjects for this semester (${escapeHtml(data.pattern)})</h4><ul>${data.compulsory.map(line).join("")}</ul>${groups}`;
            } catch (error) {
                syllabusPreview.hidden = true;
            }
        };
        ["faculty", "class_name", "semester", "academic_year", "specialisation"].forEach(name => field(name)?.addEventListener("change", refresh));
        window.setTimeout(refresh, 300);
    }

    document.querySelectorAll("[data-choose-limit]").forEach(box => {
        box.addEventListener("change", () => {
            const group = document.querySelectorAll(`input[name="${box.name}"]`);
            const limit = Number(box.dataset.chooseLimit);
            const checked = Array.from(group).filter(item => item.checked).length;
            group.forEach(item => { if (!item.checked) item.disabled = checked >= limit; });
        });
    });

    document.querySelectorAll("[data-copy-button]").forEach(button => {
        button.addEventListener("click", async () => {
            const value = button.parentElement.querySelector("[data-copy]")?.textContent.trim();
            try {
                await navigator.clipboard.writeText(value);
                button.textContent = "Copied";
            } catch (error) {
                button.textContent = "Select and copy";
            }
        });
    });

    // Client-side English-to-Marathi (Devanagari) phonetic transliteration (no API key needed).
    const marathiInputs = document.querySelectorAll("[data-marathi-translit]");
    if (marathiInputs.length) {
        const nameDict = {
            shrutika: "श्रुतिका", rahul: "राहुल", priya: "प्रिया", ganesh: "गणेश",
            vaishnavi: "वैष्णवी", shubham: "शुभम", kakade: "काकडे", patil: "पाटील",
            sharma: "शर्मा", pawar: "पवार", jadhav: "जाधव", deshmukh: "देशमुख",
            kulkarni: "कुलकर्णी", joshi: "जोशी", shinde: "शिंदे", chavan: "चव्हाण",
            sawant: "सावंत", bhosale: "भोसले", more: "मोरे", kale: "काळे",
            gaikwad: "गायकवाड", kadam: "कदम", salunkhe: "साळुंखे", thorat: "थोरात",
            nikam: "निकम", raut: "राऊत", sonawane: "सोनवणे", waghmare: "वाघमारे",
            aarti: "आरती", pooja: "पूजा", sneha: "स्नेहा", neha: "नेहा",
            ankita: "अंकिता", nikita: "निकिता", tejas: "तेजस", rohan: "रोहन",
            rohit: "रोहित", omkar: "ओंकार", sagar: "सागर", akshay: "अक्षय",
            pramod: "प्रमोद", sanjay: "संजय", vijay: "विजय", ajay: "अजय",
            anil: "अनिल", sunil: "सुनिल", mahesh: "महेश", suresh: "सुरेश",
            ramesh: "रमेश", rajesh: "राजेश", dinesh: "दिनेश", sachin: "सचिन",
            sunita: "सुनिता", anita: "अनिता", kavita: "कविता", savita: "सविता",
            manisha: "मनिषा", rekha: "रेखा", seema: "सीमा", meena: "मीना",
            varsha: "वर्षा", archana: "अर्चना", vandana: "वंदना", suvarna: "सुवर्णा",
            ashwini: "अश्विनी", pallavi: "पल्लवी", mayuri: "मयुरी", tanvi: "तन्वी",
            aditya: "आदित्य", abhishek: "अभिषेक", nikhil: "निखिल", saurabh: "सौरभ",
            pratik: "प्रतीक", rutuja: "ऋतुजा", pranjal: "प्रांजल", sakshi: "साक्षी",
            shraddha: "श्रद्धा", komal: "कोमल", diksha: "दीक्षा", payal: "पायल",
        };
        const consonants = [
            ["shr", "श्र"], ["ksh", "क्ष"], ["gny", "ज्ञ"], ["dny", "ज्ञ"],
            ["chh", "छ"], ["kh", "ख"], ["gh", "घ"], ["ch", "च"], ["jh", "झ"],
            ["th", "थ"], ["dh", "ध"], ["ph", "फ"], ["bh", "भ"], ["sh", "श"],
            ["k", "क"], ["g", "ग"], ["j", "ज"], ["t", "त"], ["d", "द"],
            ["n", "न"], ["p", "प"], ["f", "फ"], ["b", "ब"], ["m", "म"],
            ["y", "य"], ["r", "र"], ["l", "ल"], ["v", "व"], ["w", "व"],
            ["s", "स"], ["h", "ह"], ["z", "झ"], ["c", "क"], ["q", "क"],
        ];
        const vowelsInd = [
            ["aa", "आ"], ["ee", "ई"], ["oo", "ऊ"], ["ai", "ऐ"], ["au", "औ"], ["ou", "औ"],
            ["a", "अ"], ["i", "इ"], ["u", "उ"], ["e", "ए"], ["o", "ओ"],
        ];
        const matras = [
            ["aa", "ा"], ["ee", "ी"], ["oo", "ू"], ["ai", "ै"], ["au", "ौ"], ["ou", "ौ"],
            ["a", ""], ["i", "ि"], ["u", "ु"], ["e", "े"], ["o", "ो"],
        ];
        const matchToken = (str, idx, table) => {
            for (const [rom, dev] of table) {
                if (str.startsWith(rom, idx)) return [rom, dev];
            }
            return null;
        };
        const translitWord = word => {
            if (!word || /[\u0900-\u097F]/.test(word)) return word;
            const lower = word.toLowerCase();
            if (nameDict[lower]) return nameDict[lower];
            if (!/^[a-z]+$/.test(lower)) return word;
            let out = "";
            let i = 0;
            while (i < lower.length) {
                const c = matchToken(lower, i, consonants);
                if (c) {
                    const [rom, dev] = c;
                    i += rom.length;
                    const v = matchToken(lower, i, vowelsInd);
                    if (v) {
                        const [vRom] = v;
                        const matra = matras.find(([m]) => m === vRom)?.[1] ?? "";
                        out += dev + matra;
                        i += vRom.length;
                    } else if (i < lower.length) {
                        out += dev + "्";
                    } else {
                        out += dev;
                    }
                    continue;
                }
                const v = matchToken(lower, i, vowelsInd);
                if (v) {
                    out += v[1];
                    i += v[0].length;
                    continue;
                }
                out += lower[i];
                i += 1;
            }
            return out;
        };
        const toMarathi = text => text.split(/(\s+)/).map(part => (/^\s+$/.test(part) ? part : translitWord(part))).join("");

        marathiInputs.forEach(input => {
            input.addEventListener("blur", () => {
                if (!/[A-Za-z]/.test(input.value)) return;
                input.value = toMarathi(input.value);
            });
            input.addEventListener("input", () => {
                // Convert completed English words on space/separator so typing stays smooth and editable.
                if (/[A-Za-z]+\s$/.test(input.value)) {
                    input.value = toMarathi(input.value);
                }
            });
            input.closest("form")?.addEventListener("submit", () => {
                if (/[A-Za-z]/.test(input.value)) {
                    input.value = toMarathi(input.value);
                }
            });
        });

        // Auto-fill empty Marathi student name field from English full name field.
        const engName = document.querySelector("#name");
        const marathiName = document.querySelector("#devanagari_name");
        if (engName && marathiName) {
            let userEditedMarathi = Boolean(marathiName.value.trim());
            marathiName.addEventListener("input", () => {
                userEditedMarathi = Boolean(marathiName.value.trim());
            });
            const syncFromEnglish = () => {
                if (!userEditedMarathi && engName.value.trim()) {
                    marathiName.value = toMarathi(engName.value);
                }
            };
            engName.addEventListener("blur", syncFromEnglish);
            engName.addEventListener("change", syncFromEnglish);
            if (!userEditedMarathi && engName.value.trim()) {
                syncFromEnglish();
            }
        }
    }
});
