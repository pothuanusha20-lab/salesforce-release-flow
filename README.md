# Salesforce release flow

Git is the source of truth. Branches `qa`, `uat` and `main` match the QA, UAT and Production orgs.
Work branches are created by the Agentforce Deployment Assistant in the DEV org and are named
`<type>/<target>/<short-description>` (feature → qa; bugfix → qa or uat; hotfix → main).

- Open a PR from the work branch back into the branch it came from; `pr-checks` runs `branch-name`,
  `target-branch` and `validate` (check-only deploy with RunLocalTests).
- Merging an approved PR deploys automatically (`deploy.yml`). `main` waits for the `production`
  environment reviewers.
- After a deploy to `uat` or `main`, `back-merge.yml` opens a PR into the branch below.

The naming and merge rules live in `scripts/branch-rules.sh`.
