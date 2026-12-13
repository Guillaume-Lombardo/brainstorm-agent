import { VOCABULARY } from "@/lib/backend/generated/vocabulary";

import type { Messages } from "./en";

/** A question line of a stage document, in French. */
const QUESTION_RULES: readonly (readonly [RegExp, string])[] = [
  [/ \(blocking\): /, " (bloquante)\u00a0: "],
  [/ \(blocking\)(?= \| Options: |$)/, " (bloquante)"],
  [/^([^?`]*\?): /, "$1\u00a0: "],
  [/ \| Options: none \| Recommended: none$/, ""],
  [/ \| Options: /, " | Options\u00a0: "],
  [/ \| Recommended: none$/, ""],
  [/ \| Recommended: /, " | Recommandé\u00a0: "],
];

/** A text matched as it is written. */
const literal = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** Labels of the benchmark lines; what follows them was sourced. */
const { Version: VERSION, ...SOURCED } = VOCABULARY.benchmark_labels_fr;

/** French interface texts. */
export const fr: Messages = {
  brand: {
    name: "Brainstorm Agent",
    tagline: "Cadrez un projet en huit étapes validées, du premier pitch aux lots de livraison.",
  },
  common: {
    cancel: "Annuler",
    save: "Enregistrer",
    close: "Fermer",
    yes: "Oui",
    no: "Non",
  },
  preferences: {
    switchLanguage: "Switch to English",
    theme: "Thème",
    themes: { light: "Thème clair", dark: "Thème sombre", system: "Thème du système" },
    signOut: "Se déconnecter",
  },
  login: {
    title: "Connexion",
    email: "E-mail",
    password: "Mot de passe", // pragma: allowlist secret
    submit: "Se connecter",
    submitting: "Connexion…",
    or: "ou",
    sso: (provider) => `Se connecter avec ${provider}`,
    errors: {
      rateLimited: "Trop de tentatives. Attendez une minute avant de réessayer.",
      invalid: "E-mail ou mot de passe incorrect.",
      refused:
        "Connexion refusée\u00a0: le fournisseur d'identité n'a pas confirmé votre adresse e-mail.",
      failed: "La connexion a échoué. Réessayez plus tard.",
    },
  },
  sessions: {
    title: "Sessions",
    create: "Nouvelle session",
    rename: "Renommer la session",
    archives: "Archives",
    loading: "Chargement des sessions",
    empty: "Aucune session pour l'instant",
    emptyHint:
      "Une session mène un projet de son pitch à un backlog découpé en lots de livraison. Vous validez chaque étape avant d'ouvrir la suivante.",
    start: "Démarrer une session",
    columns: { title: "Titre", stage: "Étape", updated: "Modifiée" },
    archived: "Archivée",
    reviewPending: "À valider",
    renameOne: (title) => `Renommer ${title}`,
    archiveOne: (title) => `Archiver ${title}`,
    restoreOne: (title) => `Restaurer ${title}`,
    titleField: "Titre",
    titlePlaceholder: "Ex.\u00a0: planificateur de repas pour familles pressées",
    createSubmit: "Créer",
  },
  stages: VOCABULARY.stages.fr,
  fields: VOCABULARY.fields.fr as Record<string, string>,
  stageStatus: {
    locked: "Verrouillée",
    active: "En cours",
    awaiting_review: "À valider",
    validated: "Validée",
    stale: "Périmée",
  },
  workspace: {
    title: "Session",
    loading: "Chargement de la session",
    archived: "Archivée",
    stagesPanel: "Étapes",
    conversation: "Conversation",
    panels: "Panneaux",
    views: { conversation: "Conversation", stages: "Étapes", document: "Document" },
    tabs: { document: "Document", benchmark: "Benchmark", delivery: "Livraison" },
    blocked: {
      archived: "Session archivée, en lecture seule.",
      review: "Validez l'étape pour continuer.",
    },
  },
  columns: {
    names: { stages: "des étapes", document: "du document" },
    expand: (name) => `Déplier le panneau ${name}`,
    collapse: (name) => `Replier le panneau ${name}`,
    resize: (name) => `Redimensionner le panneau ${name}`,
    resizeHint: "Glisser pour redimensionner, double-cliquer pour réinitialiser",
  },
  stageDetails: {
    stale:
      "Une étape précédente a changé depuis sa rédaction. Validez celle-ci de nouveau avant de vous y fier.",
    optional: "facultatif",
    checks: (passed, total) => `${passed} contrôles réussis sur ${total}`,
    checksShort: (passed, total) => `${passed}/${total} contrôles`,
    coverage: { clear: "clair", partial: "partiel", missing: "manquant" },
    edit: (field) => `Modifier ${field}`,
    value: (field) => `Valeur de ${field}`,
    oneItemPerLine: "Un élément par ligne.",
  },
  divider: {
    next: (stage) => `Nouvelle étape ${stage}`,
    back: (stage) => `Retour à ${stage}`,
  },
  review: {
    region: "Validation",
    ready: (stage) => `Prêt à valider\u00a0: ${stage}`,
    approve: "Valider",
    requestChanges: "Faire corriger",
    reject: "Refuser",
    rejectTitle: "Refuser l'étape",
    note: "Note",
    send: "Envoyer",
    reopen: (stage) => `Rouvrir ${stage}`,
    reopenHint: "La rouvrir rend les étapes suivantes périmées.",
    read: "Lire le document",
  },
  chat: {
    empty: "Présentez votre projet.",
    start: "Démarrer cette étape",
    message: "Message",
    placeholder: "Votre message…",
    send: "Envoyer",
    queue: "Mettre en attente",
    queueHint: "Mettre en attente jusqu'à la fin du tour en cours",
    stop: "Ne plus attendre la réponse",
    waiting: "Réponses en attente",
    queued: "Envoi groupé à la fin du tour en cours.",
    unsent: "Pas encore envoyé.",
    sendNow: "Envoyer maintenant",
    kept: "Conservé",
    remove: "Retirer de l'attente",
    retry: "Réessayer",
    status: {
      sending: "Envoi…",
      analyzing: "Analyse de votre message…",
      opening: "Préparation de l'étape…",
      document: "Mise à jour du document…",
    },
  },
  document: {
    loading: "Chargement du document",
    updating: "Mise à jour du document…",
    colon: "\u00a0:",
    yesNo: { yes: "oui", no: "non" },
    itemFields: VOCABULARY.item_fields.fr,
    empty: "Pas encore de document pour cette étape.",
    historyFailed:
      "L'historique des versions n'a pas pu être lu : les versions déjà reçues sont affichées.",
    version: "Version",
    latest: "dernière",
    compare: (version) => `Comparer à la v${version}`,
    loadingDiff: "Chargement des différences",
    noChange: "Aucune différence entre ces versions.",
    reviewNotes: "Notes de validation",
    stillMissing: (field: string) => `Encore manquant\u00a0: ${field}`,
    record: "Champs et contrôles",
    commentOn: (heading) => `Commenter ${heading}`,
    addComment: "Ajouter le commentaire",
    consumed: "(pris en compte)",
    pending: "(utilisé à la prochaine réponse)",
    lines: VOCABULARY.document_lines_fr as Record<string, string>,
    slice: "Lot ",
    stage: "Étape ",
    sections: {
      "Open Questions": QUESTION_RULES,
      // Since the gaps and the questions share one section.
      "Open Questions and Uncertainties": QUESTION_RULES,
      Assumptions: [[/ \(to confirm\)$/, " (à confirmer)"]],
      Risks: [
        [/ \| impact: /, " | impact\u00a0: "],
        [/ \| probability: /, " | probabilité\u00a0: "],
        [/ \| mitigation: /, " | parade\u00a0: "],
        [/ \| action: /, " | action\u00a0: "],
      ],
      // Only the line of the total: a check may quote the words.
      Readiness: [[/^(\d+\/\d+) passed\/total$/, "$1 contrôles validés"]],
      Clarifications: [
        [/^Q: /, "Q\u00a0: "],
        [/ \/ A: /, " / R\u00a0: "],
      ],
      "Transition Decision": [
        [/^Stage clear enough: yes$/, "Étape assez claire\u00a0: oui"],
        [/^Stage clear enough: no$/, "Étape assez claire\u00a0: non"],
      ],
      Benchmark: [[/^Version: /, `${VERSION}\u00a0: `]],
      "Facts (sourced snippets)": Object.entries(SOURCED).map(
        ([label, word]) =>
          [new RegExp(`^(\\s*- )${literal(label)}: `), `$1${word}\u00a0: `] as const,
      ),
      // A feature the benchmark found is followed by its recommendation, then its justification:
      // only the first recommendation is the template's.
      "Assumptions (to confirm)": [
        [
          /^(.*?): (adopt|adapt|skip) — /,
          (_: string, feature: string, value: string) =>
            `${feature}\u00a0: ${VOCABULARY.recommendations.fr[value as "adopt" | "adapt" | "skip"]} — `,
        ],
      ],
      "Delivery waves": [
        [/^Wave (\d+): /, "Vague $1\u00a0: "],
        [
          /^Unavailable: (.*)$/,
          (_: string, reason: string) =>
            `Indisponible\u00a0: ${(VOCABULARY.wave_issues_fr as Record<string, string>)[reason] ?? reason}`,
        ],
      ],
      "Backlog items": [[/^None$/, "Aucun"]],
      "Owned domain": [[/^Cross-cutting foundation$/, "Socle transverse"]],
      "Consumed contracts": [[/^None$/, "Aucun"]],
      "Declared dependencies": [[/^None$/, "Aucune"]],
      "Integration scenarios": [
        [/^Given /, "Étant donné "],
        [/^When /, "Quand "],
        [/^Then /, "Alors "],
      ],
    },
  },
  questions: {
    region: "Questions à traiter",
    queueing: "Analyse en cours. Les réponses choisies maintenant partiront ensemble à la fin.",
    recommended: "recommandé",
    together: (count) => `Une réponse pour ces ${count}\u00a0questions\u00a0:`,
    help: {
      title: "Besoin d'aide sur une question\u00a0?",
      suggest: "Proposer des réponses",
      simpler: "Question plus simple",
    },
    helpMenu: "Aide",
    helpAbout: (help, name) => `${help}\u00a0: ${name}`,
  },
  research: {
    region: "Benchmark",
    run: "Rechercher des produits similaires",
    running: "Recherche en cours…",
    saving: "Enregistrement…",
    unreadable: "Impossible de lire le benchmark.",
    unavailable: "Recherche indisponible.",
    failed: "La recherche a échoué. Réessayez.",
    saveFailed: "Impossible d'enregistrer la sélection.",
    reloadFailed: "Impossible de relire le benchmark. Rechargez-le avant d'enregistrer.",
    reload: "Recharger",
    summary: (version) => `Benchmark v${version}`,
    kept: (count) =>
      count === 0
        ? "aucune fonctionnalité retenue"
        : count === 1
          ? "1 fonctionnalité retenue"
          : `${count} fonctionnalités retenues`,
    none: "Aucun produit sourcé trouvé.",
    product: "Produit",
    features: "Fonctionnalités",
    price: "Prix",
    priceUnknown: "inconnu",
    seenIn: (products, justification) => `${products}\u00a0: ${justification}`,
    source: "Source",
    choose: "Fonctionnalités proposées",
    recommendation: VOCABULARY.recommendations.fr,
    save: "Retenir la sélection",
    stored: "retenue",
  },
  delivery: {
    empty: "Les lots apparaissent à la dernière étape.",
    stale: "Le plan de livraison est périmé\u00a0: revalidez l'étape de découpage.",
    pending: "Les vagues apparaissent quand le plan passe ses contrôles.",
    loading: "Chargement du plan de livraison",
    waves: "Vagues et dépendances",
    slices: "Lots",
    contracts: "Matrice des contrats",
    wave: (index) => `Vague ${index}`,
    graph: "Graphe des dépendances entre lots",
    dependsOn: "Dépend de\u00a0:",
    none: "aucun",
    stubs: "Bouchons\u00a0:",
    given: (text) => `Étant donné ${text}`,
    when: (text) => `quand ${text}`,
    then: (text) => `alors ${text}`,
    contract: "Contrat",
    noContract: "Aucun contrat déclaré.",
    owner: "porteur",
    consumer: "consommateur",
    legend: "O\u00a0: lot porteur · C\u00a0: lot consommateur",
  },
  exports: {
    button: "Exporter",
    archive: "Tous les documents (ZIP)",
    markdown: "Document de cadrage (Markdown)",
    json: "Session (JSON)",
    slice_specs: "Spécifications des lots (Markdown)",
    backlog_json: "Backlog et vagues (JSON)",
    unavailable: "Export indisponible",
  },
  errors: {
    generic: "Une erreur est survenue",
    unexpected: "Erreur inattendue.",
    unauthorized: "Session expirée",
    unauthorizedHint: "Reconnectez-vous pour continuer.",
    signIn: "Se connecter",
    forbidden: "Accès refusé",
    forbiddenHint: "Vous n'avez pas accès à cette session.",
    not_found: "Introuvable",
    conflict: "Impossible pour le moment",
    review_pending: "Validation en attente",
    reviewPendingHint: "Validez l'étape ou faites-la corriger avant d'écrire.",
    session_archived: "Session archivée",
    stage_changed: "L'étape a changé",
    selection_changed: "La sélection a changé",
    rate_limited: "Trop de requêtes",
    rateLimitedHint: "Réessayez dans un instant.",
    retryIn: (seconds) => `Réessayez dans ${seconds} s.`,
    llm_error: "L'assistant n'a pas répondu",
    validation_error: "Requête invalide",
    backend_unavailable: "Service indisponible",
  },
  server: {
    // Application errors
    "This session is still busy with another request; retry in a moment.":
      "Cette session traite déjà une autre demande. Réessayez dans un instant.",
    "Cannot process a new user message while a human review is pending.":
      "Une validation est en attente.",
    "This session has no pending human review.": "Aucune validation n'est en attente.",
    "This stage cannot be opened: it already started.": "Cette étape a déjà démarré.",
    "Only the current stage can be opened.": "Seule l'étape en cours peut être démarrée.",
    "Review does not match the pending stage.":
      "Cette validation ne correspond pas à l'étape en attente.",
    "These questions are no longer open. Read the latest questions before answering.":
      "Ces questions ne sont plus ouvertes. Lisez les dernières questions avant de répondre.",
    "The stage changed since this review was shown. Read it again before deciding.":
      "L'étape a changé depuis l'affichage de cette validation. Relisez-la avant de décider.",
    "Only an earlier visited stage can be reopened.":
      "Seule une étape précédente déjà visitée peut être rouverte.",
    "Reopen the stage before editing it.": "Rouvrez l'étape avant de la modifier.",
    "The session moved to another stage meanwhile. Read it again before sending.":
      "La session est passée à une autre étape entre-temps. Relisez-la avant d'envoyer.",
    "Another tab saved a different selection meanwhile. Check it before saving yours.":
      "Un autre onglet a enregistré une autre sélection entre-temps. Vérifiez-la avant d'enregistrer la vôtre.",
    "This session is archived. Unarchive it before changing it.":
      "Cette session est archivée. Désarchivez-la avant de la modifier.",
    "Edit does not match the stage contract.": "Cette valeur ne convient pas à ce champ.",
    "Document version was not found.": "Version du document introuvable.",
    "Delivery slicing must be completed and revalidated before export.":
      "Terminez et revalidez le découpage en lots avant l'export.",
    "Delivery plan is not ready for export.": "Le plan de livraison n'est pas prêt pour l'export.",
    "The turn failed; retry the request.": "Le tour a échoué. Réessayez.",
    "The turn stopped responding; retry the request.": "Le tour ne répond plus. Réessayez.",
    "The response was interrupted. The session was reloaded.":
      "La réponse a été interrompue. La session a été rechargée.",
    "Unexpected error.": "Erreur inattendue.",
    "Unexpected server error.": "Erreur inattendue du serveur.",
    "The language model failed to answer. Try again.":
      "Le modèle de langage n'a pas répondu. Réessayez.",
    "The language model took too long to answer. Try again.":
      "Le modèle de langage a mis trop de temps à répondre. Réessayez.",
    "The backend is unreachable.": "Le service est injoignable.",
    "The backend is unavailable. Try again.": "Le service est indisponible. Réessayez.",
    "The request does not match the backend contract.": "La requête est invalide.",
    "Rate limit exceeded.": "Trop de requêtes.",
    // Readiness rules, worded by the backend.
    ...VOCABULARY.checks_fr,
  },
};
