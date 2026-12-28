// Package model — доменные типы комплекса ведения записей-определений.
package model

// Режим перечня целевых функций.
const (
	ModeParallel   = "parallel"   // функции выполняются одновременно
	ModeSequential = "sequential" // функции выполняются последовательно (порядок = Seq)
)

// Режимами связи детей предикатов.
const (
	RelAll = "all" // одновременно
	RelAny = "any" // один из
)

// Запись — определение понятия.
// ID — ручной идентификатор (часто англоязычная версия наименования),
// уникален во всей базе; связи между записями идут по ID.
// Name — наименование записи, также уникально во всей базе.
type Record struct {
	ID         string     `json:"id"`
	Name       string     `json:"name"`
	Comment    string     `json:"comment"`
	Predicates []TreeNode `json:"predicates"` // дерево предикатов
	Functions  []FuncNode `json:"functions"`  // перечень целевых функций (дерево строк)
	FuncMode   string     `json:"func_mode"`  // ModeParallel | ModeSequential
	Links      []string   `json:"links"`      // ID записей, на которые ссылается определение

	// Вычисляемые поля (не хранятся): предупреждения целостности графа ссылок.
	Cycle       bool     `json:"cycle,omitempty"`        // запись участвует в цикле ссылок
	MissingRefs []string `json:"missing_refs,omitempty"` // ссылки на несуществующие ID
}

// TreeNode — строка дерева предикатов с комментарием и детьми.
// Relation задаёт вариант объединения детей данного узла:
// "одновременно" (все) или "один из" (любой). Seq — порядок вывода.
type TreeNode struct {
	Text     string     `json:"text"`
	Comment  string     `json:"comment"`
	Relation string     `json:"relation"` // RelAll | RelAny — для детей этого узла
	Seq      int        `json:"seq"`
	Children []TreeNode `json:"children,omitempty"`
}

// FuncNode — строка перечня целевых функций (может иметь детей — уточнения),
// комментарий и порядок. Seq при ModeSequential задаёт порядок действия.
type FuncNode struct {
	Text     string     `json:"text"`
	Comment  string     `json:"comment"`
	Seq      int        `json:"seq"`
	Children []FuncNode `json:"children,omitempty"`
}

// Validate проверяет базовую корректность записи.
func (r *Record) Validate() error {
	if r.ID == "" {
		return &ValidationError{Msg: "Идентификатор записи обязателен"}
	}
	if r.Name == "" {
		return &ValidationError{Msg: "Наименование записи обязательно"}
	}
	switch r.FuncMode {
	case ModeParallel, ModeSequential:
	default:
		return &ValidationError{Msg: "Некорректный режим перечня функций"}
	}
	return validateTree(r.Predicates)
}

func validateTree(nodes []TreeNode) error {
	for _, n := range nodes {
		if n.Text == "" {
			return &ValidationError{Msg: "Пустая строка в дереве предикатов"}
		}
		switch n.Relation {
		case RelAll, RelAny:
		default:
			return &ValidationError{Msg: "Некорректный вариант связи детей («одновременно»/«один из»)"}
		}
		if err := validateTree(n.Children); err != nil {
			return err
		}
	}
	return nil
}

// ValidationError — ошибка валидации модели.
type ValidationError struct{ Msg string }

func (e *ValidationError) Error() string { return e.Msg }
