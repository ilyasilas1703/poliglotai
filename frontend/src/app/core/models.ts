export type Level = 'A0' | 'A1' | 'A2' | 'B1' | 'B2' | 'C1';
export type NativeLanguage = 'kk' | 'ru';
export type Pronoun = 'I' | 'you' | 'we' | 'they' | 'he' | 'she';
export type Tense = 'future' | 'present' | 'past';
export type Form = 'question' | 'affirmative' | 'negative';
export type WordStatus = 'new' | 'learning' | 'learned' | 'known';

export interface Profile {
  /** Language of rule explanations and translations in the AI chat. */
  native_language: NativeLanguage;
  target_language: 'en';
  level: Level;
  daily_new_limit: 5 | 10 | 15 | 20;
  daily_minutes: number;
  /** The day's AI conversation goal in minutes; 0 = words only. */
  daily_chat_minutes: 0 | 5 | 10 | 15 | 20;
  onboarded: boolean;
  /** Daily email when the learner has not studied yet that day. */
  reminder_enabled: boolean;
  reminder_hour: number;
}

export interface User {
  /** Given in the admin: opens the teacher's cabinet. */
  is_teacher: boolean;
  id: number;
  email: string;
  name: string;
  email_verified: boolean;
  totp_enabled?: boolean;
  profile: Profile;
}

export interface LoginResponse {
  id?: number;
  email?: string;
  name?: string;
  email_verified?: boolean;
  is_teacher?: boolean;
  totp_enabled?: boolean;
  profile?: Profile;
  requires_2fa?: boolean;
  temp_token?: string;
}

export interface Setup2FAResponse {
  totp_enabled: boolean;
  secret?: string;
  otpauth_url?: string;
}

export interface Word {
  id: number;
  word: string;
  translation_kk: string;
  ipa: string;
  is_verb: boolean;
  past: string;
  is_irregular: boolean;
  example_en: string;
  example_kk: string;
  topic: string;
  course_step: number | null;
  source: 'course' | 'chat' | 'wiktionary';
  status: WordStatus;
  stage: number;
  /** Only on cards due for review: the exercise that checks the word at its stage. */
  quiz?: ReviewQuiz;
}

/** choice: pick the Kazakh translation; listen: hear the word, pick its spelling; type: write the English word. */
export interface ReviewQuiz {
  mode: 'choice' | 'listen' | 'type';
  options?: string[];
}

export interface Part {
  text: string;
  kind: 'plain' | 'aux' | 'ending' | 'irregular';
}

export interface Cell {
  tense: Tense;
  form: Form;
  text: string;
  parts: Part[];
}

export interface VerbForms {
  verb: Word;
  pronoun: Pronoun;
  cells: Cell[];
}

export interface Today {
  review: Word[];
  new: Word[];
  new_limit: number;
  new_left: number;
  intervals: number[];
}

export interface AnswerResult {
  word_id: number;
  status: WordStatus;
  stage: number;
  next_review_date: string | null;
  again_today: boolean;
}

export interface ReviewCheck extends AnswerResult {
  correct: boolean;
  /** Accepted with one typo: the right spelling is shown. */
  almost: boolean;
  right: string;
}

export interface GoalTask {
  key: 'reviews' | 'new' | 'trainer' | 'chat';
  target: number;
  done: number;
  complete: boolean;
  scenario?: string;
}

export interface Progress {
  /** Badges earned since the learner last looked. */
  new_achievements: AchievementNews[];
  stats: { learning: number; learned: number; due: number; accuracy: number | null; streak: number };
  stages: { stage: number; count: number }[];
  not_started: number;
  learned_of: { learned: number; total: number };
  goal: { tasks: GoalTask[]; done: number; total: number };
}

export interface TrainerStats {
  total: number;
  correct: number;
  accuracy: number | null;
  streak: number;
}

export interface TrainerTask {
  verb: { id: number; word: string; translation_kk: string };
  pronoun: Pronoun;
  pronoun_kk: string;
  tense: Tense;
  tense_kk: string;
  form: Form;
  form_kk: string;
  from_learning: boolean;
}

export interface CheckResult {
  correct: boolean;
  expected: string;
  parts: Part[];
  stats: TrainerStats;
}

/** done: check passed and words started; open: unlocked; locked: after an unfinished step; soon: not published. */
export type StepStatus = 'done' | 'open' | 'locked' | 'soon';

export interface CourseStep {
  number: number;
  title_kk: string;
  title_en: string;
  description_kk: string;
  status: StepStatus;
  words_total: number;
  words_started: number;
  words_learned: number;
  percent: number;
  lessons_total: number;
  lessons_done: number;
  quiz_total: number;
  quiz_best: number | null;
  quiz_passed: boolean;
}

export interface PracticeQuestion {
  prompt: string;
  prompt_kk: string;
  options: string[];
  answer: string;
  why_kk: string;
}

export interface LessonBlock {
  title_kk: string;
  text_kk: string;
  examples: { en: string; kk: string }[];
  practice: PracticeQuestion[];
}

export interface Exercise {
  type: 'choice' | 'input';
  prompt: string;
  prompt_kk: string;
  options?: string[];
}

export interface StepDetail extends CourseStep {
  intro_kk: string;
  lesson: LessonBlock[];
  exercises: Exercise[];
  words: Word[];
  pass_percent: number;
}

export interface StepCheckResult {
  items: { correct: boolean; right: string }[];
  score: number;
  total: number;
  percent: number;
  passed: boolean;
  step: CourseStep;
  opened_step: number | null;
}

export type ChatMode = 'dialog' | 'builder' | 'free';

export interface Scenario {
  slug: string;
  title_kk: string;
  max_turns: number;
}

export interface Correction {
  wrong: string;
  right: string;
  explanation_kk: string;
  verb: string | null;
  pronoun: Pronoun | null;
  tense: Tense | null;
  form: Form | null;
}

export interface NewWord {
  word: string;
  translation_kk: string;
}

export interface ChatMessage {
  id: number;
  role: 'user' | 'assistant';
  text: string;
  translation_kk: string;
  hint_en: string;
  new_words: NewWord[];
  correct: boolean | null;
  corrections: Correction[];
  created_at: string;
}

export interface Conversation {
  id: number;
  mode: ChatMode;
  scenario: Scenario | null;
  finished: boolean;
  created_at: string;
  messages: ChatMessage[];
}

export interface ChatUsage {
  used: number;
  limit: number;
}

export interface SendResult {
  user_message: ChatMessage;
  assistant_message: ChatMessage;
  finished: boolean;
  off_topic: boolean;
  usage: ChatUsage;
}

export interface ChatSummary {
  written: number;
  correct: number;
  top_errors: (Correction & { count: number; cell_label_kk: string })[];
  new_words: (NewWord & { added: boolean })[];
  usage: ChatUsage;
}

export interface AchievementNews {
  key: string;
  title_kk: string;
  description_kk: string;
  icon: string;
}

export interface Badge extends AchievementNews {
  target: number;
  current: number;
  unlocked_at: string | null;
}

export interface WeekDay {
  date: string;
  weekday_kk: string;
  reviews: number;
  new_words: number;
  trainer: number;
  chat: number;
  total: number;
}

export interface WeekSummary {
  days: WeekDay[];
  total: number;
  previous_total: number;
  active_days: number;
  reviews: number;
  new_words: number;
  sentences: number;
  chat_messages: number;
  accuracy: number | null;
  learned: number;
  streak: number;
  achievements: string[];
}

export interface PlacementQuestion extends Exercise {
  step: number;
}

export interface PlacementResult {
  items: { correct: boolean; right: string }[];
  score: number;
  total: number;
  steps_credited: number[];
  level: Level;
}

export interface TeacherGroup {
  id: number;
  name: string;
  code: string;
  created_at: string;
  students: number;
}

export interface StudentRow {
  id: number;
  name: string;
  email: string;
  last_active: string | null;
  streak: number;
  active_days_week: number;
  words_learning: number;
  words_learned: number;
  steps_done: number;
  current_step: number | null;
  current_step_title: string;
  accuracy_30d: number | null;
}

export interface GroupMistake {
  tense: Tense;
  form: Form;
  label_kk: string;
  mistakes: number;
  learners: number;
}

export interface TeacherGroupDetail extends TeacherGroup {
  rows: StudentRow[];
  mistakes: GroupMistake[];
}

export interface MyGroup {
  id: number;
  name: string;
  teacher: string;
}
