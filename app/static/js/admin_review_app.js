(() => {
    const reviewSections = [...document.querySelectorAll('[data-review-section]')];
    const reviewedSections = new Set(reviewSections.filter(section => section.dataset.reviewed === 'true'));
    const savingSections = new Set();
    const failedSections = new Set();
    const finalDecision = document.getElementById('final-decision');
    const decisionFields = document.getElementById('final-decision-fields');
    const reviewProgress = document.getElementById('review-progress');
    const saveError = document.getElementById('review-save-error');
    const reviewForm = document.getElementById('review-form');
    const conflictOptions = document.querySelectorAll('input[name="PolicyConflict"]');
    const trueOption = document.querySelector('input[name="PolicyConflict"][value="True"]');
    const policyField = document.getElementById('policy-field');
    const policySelect = document.getElementById('id_RelatedPolicy');
    const findingsInput = document.getElementById('id_Findings');
    const decisionSelect = document.getElementById('id_Decision');
    const rationaleInput = document.getElementById('id_Rationale');
    const decisionDialog = document.getElementById('decision-dialog');
    const makeDecisionButton = document.getElementById('make-decision');
    const cancelDecisionButton = document.getElementById('cancel-decision');
    let reopenDecision = reviewForm.dataset.reopenDecision === 'true';

    findingsInput.setAttribute('aria-describedby', 'findings-hint');

    function updateDialogRequirements() {
        decisionSelect.required = decisionDialog.open;
        findingsInput.required = decisionDialog.open;
        rationaleInput.required = decisionDialog.open && (
            decisionSelect.value === 'Rejected' || decisionSelect.value === 'Conditonally Approved'
        );
    }

    function openDecision() {
        if (makeDecisionButton.disabled) return;
        decisionDialog.showModal();
        updateDialogRequirements();
    }

    function updateReviewState() {
        reviewSections.forEach(section => {
            const reviewed = reviewedSections.has(section);
            section.dataset.reviewed = String(reviewed);
            const status = section.querySelector('[data-review-status]');
            status.textContent = reviewed ? 'REVIEWED' : savingSections.has(section) ? 'SAVING...' : 'UNREVIEWED';
            status.dataset.reviewed = String(reviewed);
        });
        saveError.hidden = failedSections.size === 0;
        const reviewed = reviewedSections.size === reviewSections.length;
        decisionFields.disabled = !reviewed;
        finalDecision.setAttribute('aria-disabled', String(!reviewed));
        reviewProgress.textContent = reviewed
            ? 'All assessment sections reviewed. Final Decision is unlocked.'
            : `Reviewed ${reviewedSections.size} of ${reviewSections.length} sections. Expand every assessment box above to unlock Final Decision.`;
        makeDecisionButton.disabled = !reviewed || !findingsInput.value.trim();
        if (reviewed && reopenDecision) {
            reopenDecision = false;
            openDecision();
        }
    }

    async function saveSectionReview(section) {
        if (reviewedSections.has(section) || savingSections.has(section)) return;
        savingSections.add(section);
        updateReviewState();
        try {
            const response = await fetch(reviewForm.dataset.progressUrl, {
                method: 'POST',
                headers: {'Accept': 'application/json'},
                body: new URLSearchParams({
                    assessment_id: reviewForm.dataset.assessmentId,
                    section: section.dataset.reviewSection,
                }),
                keepalive: true,
            });
            if (!response.ok || response.redirected) throw new Error('Could not save review progress.');
            const data = await response.json();
            if (!Array.isArray(data.reviewed_sections) || !data.reviewed_sections.includes(section.dataset.reviewSection)) {
                throw new Error('Review progress was not saved.');
            }
            reviewSections.forEach(candidate => {
                if (data.reviewed_sections.includes(candidate.dataset.reviewSection)) {
                    reviewedSections.add(candidate);
                    failedSections.delete(candidate);
                }
            });
        } catch (error) {
            if (!reviewedSections.has(section)) failedSections.add(section);
        } finally {
            savingSections.delete(section);
            updateReviewState();
        }
    }

    reviewSections.forEach(section => {
        section.addEventListener('toggle', () => {
            if (section.open) {
                saveSectionReview(section);
            }
            updateReviewState();
        });
    });
    findingsInput.addEventListener('input', updateReviewState);
    reviewForm.addEventListener('submit', event => {
        if (decisionFields.disabled) {
            event.preventDefault();
        } else if (event.submitter?.value === 'decide' && !findingsInput.value.trim()) {
            event.preventDefault();
            decisionDialog.close();
            findingsInput.focus();
        }
    });

    function updatePolicyField() {
        const needsPolicy = trueOption.checked;
        policyField.hidden = !needsPolicy;
        policySelect.required = needsPolicy;
    }
    conflictOptions.forEach(option => option.addEventListener('change', updatePolicyField));
    decisionSelect.addEventListener('change', updateDialogRequirements);
    makeDecisionButton.addEventListener('click', openDecision);
    cancelDecisionButton.addEventListener('click', () => decisionDialog.close());
    decisionDialog.addEventListener('close', updateDialogRequirements);
    updatePolicyField();
    updateDialogRequirements();
    updateReviewState();
})();
