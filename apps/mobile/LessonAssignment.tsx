import { useCallback, useEffect, useState } from "react";
import { Text, TextInput, View } from "react-native";
import { loadAssignment, submitAssignment } from "./api";
import type { AssignmentSubmission, CourseLanguage } from "./api";
import { useTranslate } from "./localization";
import { styles } from "./styles";
import { Button, ErrorNotice, useResource } from "./ui";

export function LessonAssignment({
  token,
  course,
  lesson,
  language,
  done,
  onSubmitted,
}: {
  token: string;
  course: string;
  lesson: string;
  language: CourseLanguage;
  done: boolean;
  onSubmitted: () => void;
}) {
  const t = useTranslate();
  const load = useCallback(
    (signal: AbortSignal) => loadAssignment(token, course, lesson, language, signal),
    [token, course, lesson, language],
  );
  const { value: assignment, error, refresh } = useResource(load);
  const [answer, setAnswer] = useState("");
  const [result, setResult] = useState<AssignmentSubmission>();
  const [sending, setSending] = useState(false);
  const [submitError, setSubmitError] = useState<unknown>();
  const submission = result ?? assignment?.my_submission;

  useEffect(() => {
    if (submission) setAnswer(submission.answer);
  }, [submission]);

  if (error) return <ErrorNotice error={error} retry={refresh} />;
  if (!assignment) return null;
  const passed = submission?.passed === true;

  async function send() {
    if (!answer.trim() || sending) return;
    setSending(true);
    setSubmitError(undefined);
    try {
      setResult(await submitAssignment(token, course, lesson, language, answer.trim()));
      onSubmitted();
    } catch (failure) {
      setSubmitError(failure);
    } finally {
      setSending(false);
    }
  }

  return (
    <View style={styles.notice}>
      <Text accessibilityRole="header" style={styles.listTitle}>
        {assignment.title}
      </Text>
      <Text style={styles.body}>{assignment.instructions}</Text>
      {assignment.ai_grading && <Text style={styles.category}>{t("assignmentAiGrading")}</Text>}
      {assignment.required && <Text style={styles.muted}>{t("requiredExercise")}</Text>}
      {submission?.passed != null && (
        <Text style={styles.muted}>{t(passed ? "exerciseAccepted" : "exerciseNeedsRevision")}</Text>
      )}
      {submission && (
        <Text accessibilityLiveRegion="polite" style={styles.body}>
          {submission.status === "graded"
            ? `${t("assignmentResult")} · ${submission.score}/${assignment.max_score}${submission.feedback ? `\n${submission.feedback}` : ""}`
            : t(assignment.ai_grading ? "assignmentNoAiGrade" : "assignmentPending")}
        </Text>
      )}
      {done && !passed && (
        <>
          <TextInput
            accessibilityLabel={t("assignmentAnswer")}
            placeholder={t("assignmentAnswer")}
            style={styles.input}
            value={answer}
            onChangeText={setAnswer}
            multiline
            maxLength={20000}
            editable={!sending}
          />
          <Button
            title={t(
              sending
                ? "assignmentChecking"
                : assignment.ai_grading
                  ? "assignmentSubmitForAi"
                  : "assignmentSubmit",
            )}
            disabled={sending || !answer.trim()}
            onPress={() => void send()}
          />
        </>
      )}
      {submitError !== undefined && <ErrorNotice error={submitError} />}
    </View>
  );
}
