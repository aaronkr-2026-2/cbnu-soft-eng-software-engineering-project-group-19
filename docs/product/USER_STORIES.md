# User stories

These stories use the roles in the [personas](PERSONAS.md).

## Self-paced learner

- As a learner, I want to browse and preview courses so I can choose a course before enrolling.
- As a learner, I want to mark lessons complete and see my progress so I know what remains.
- As a learner, I want to take lesson quizzes and a final exam so I can check my understanding.
- As a learner, I want to see my certificates so I can share evidence of courses I have completed.

## Course author

- As a course author, I want to create and edit courses, lessons, and quizzes so I can maintain course content.
- As a course author, I want to publish or unpublish a course so I can control when learners can enroll.
- As a course author, I want enrollment, completion, rating, and exam statistics so I can improve my course.

## Certificate verifier

- As a verifier, I want to enter a certificate verification code without signing in so I can check its recorded status.
- As a verifier, I want the result to identify the course and certificate holder so I can compare it with the document presented.

## Acceptance checks

- A published course can be previewed before enrollment.
- Learners can view their saved lesson progress and quiz results.
- The final exam becomes available after the course lessons are completed.
- First certificate issuance requires a passing result and fresh passkey verification.
- Public verification checks a certificate code without a learner account.

See the [testing guide](../guides/TESTING.md) for the regression suite.
