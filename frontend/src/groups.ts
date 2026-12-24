/**
 * تقسيم الشاشات حسب المستخدم (2.6.0).
 *
 * المشكلة التي حُلّت: الأدوار موجودة في قاعدة البيانات منذ 2.0.0، لكن قاعدة الإظهار كانت
 * «يكفي أن تملك صلاحية واحدة من الشاشة لتراها كاملة»، فصار المحاسب يرى 12 شاشة من 15
 * (فيها المخازن والمشتريات والصيانة) — وهذا مصدر التوهان الذي شكا منه المستخدم.
 *
 * الحل هنا **تنظيم عرض** فقط، وليس أماناً: الخادم يظل يرفض أي طلب بلا صلاحية. ما نفعله
 * أن كل مستخدم يبدأ من مجموعته، وكل شاشة تُعلن لمن تُعرض (`userGroups` في App.tsx).
 * لا تُعرض للمستخدم أي شاشة خارج مجموعته، حتى لو امتلك صلاحية تقنية عليها؛
 * طلبات الخادم تظل الحاجز الأمني النهائي لكل عملية وبيان.
 *
 * الأدوار الخمسة في النظام: admin · manager ·
 * accountant · warehouse · operator
 */

export type UserGroup = "OPS" | "ACC" | "STOCK" | "ADMIN" | "MANAGER";

export interface UserGroupDef {
  key: UserGroup;
  /** اسم المجموعة كما يراه المستخدم في القائمة */
  title: string;
  /** سطر واحد يشرح لمن هذه المجموعة */
  hint: string;
  /** الشاشة التي يفتح عليها أصحاب المجموعة (مفتاح محطة عمل) */
  home: string;
}

export const USER_GROUPS: UserGroupDef[] = [
  { key: "OPS", title: "تشغيل", hint: "شاشة الخط · بدء إنتاج ودفعات · كفاءة الخط والتوقفات", home: "S11" },
  { key: "MANAGER", title: "إدارة المصنع", hint: "كل الأقسام: التشغيل والخامات والمنتج النهائي والعملاء والتقارير", home: "S11" },
  { key: "ACC", title: "حسابات", hint: "العملاء والفواتير · المشتريات · التقارير والإقفال · الخزينة", home: "S11" },
  { key: "STOCK", title: "مخازن", hint: "الخامات والجرد · المنتج النهائي والتسليم · المشتريات وقطع الغيار", home: "S11" },
  { key: "ADMIN", title: "إدارة", hint: "اليوم + إدارة النظام: المستخدمون والصلاحيات والإعدادات والسجلات", home: "S11" },
];

/** الدور ← المجموعة. كل دور يفتح مجموعة عمل واحدة ثابتة. */
export const GROUP_BY_ROLE: Record<string, UserGroup> = {
  admin: "ADMIN",
  manager: "MANAGER",
  accountant: "ACC",
  warehouse: "STOCK",
  operator: "OPS",
};

export const groupForRole = (roleCode?: string | null): UserGroup =>
  (roleCode && GROUP_BY_ROLE[roleCode]) || "OPS";

export const groupTitle = (g: UserGroup): string => USER_GROUPS.find((x) => x.key === g)?.title || "";

export const homeForGroup = (g: UserGroup): string => USER_GROUPS.find((x) => x.key === g)?.home || "F1";

/** هل تُعرض هذه الشاشة لهذه المجموعة؟ (شاشة بلا `userGroups` = للجميع) */
export const screenInGroup = (groups: UserGroup[] | undefined, g: UserGroup | "ALL"): boolean => {
  // غياب الحقل = شاشة للجميع. مصفوفة فارغة = شاشة **قديمة** دُمجت في شاشة أحدث، فلا تظهر
  // في القائمة الرئيسية لأي أحد — ولا لمدير النظام في وضع «كل الشاشات» — بل في قسم
  // «شاشات قديمة» مطوي. (2.9.1: كانت تظهر له فتصير قائمته عشرين سطراً فيها المكرر.)
  if (groups === undefined) return true;
  if (groups.length === 0) return false;
  if (g === "ALL") return true;
  return groups.includes(g);
};
