// Package store — хранение записей в SQLite (pure-Go драйвер modernc.org/sqlite),
// пользователи с паролями bcrypt, журнал аудита, граф ссылок и поиск циклов.
package store

import (
	"database/sql"
	"errors"
	"fmt"
	"sort"
	"strings"

	_ "modernc.org/sqlite"

	"records/internal/model"
)

// ErrNotFound — запись/пользователь не найдены.
var ErrNotFound = errors.New("не найдено")

// ErrExists — дубликат уникального поля (ID или Name).
var ErrExists = errors.New("уже существует")

// Store — обёртка над базой SQLite.
type Store struct{ db *sql.DB }

const schema = `
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS users (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  login         TEXT NOT NULL UNIQUE COLLATE NOCASE,
  pass_hash     TEXT NOT NULL,
  created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS records (
  id         TEXT PRIMARY KEY,          -- ручной идентификатор записи
  name       TEXT NOT NULL UNIQUE COLLATE NOCASE,
  comment    TEXT NOT NULL DEFAULT '',
  func_mode  TEXT NOT NULL DEFAULT 'parallel',
  updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS predicates (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  record_id TEXT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
  parent    INTEGER NOT NULL DEFAULT 0,      -- 0 = корень уровня
  seq       INTEGER NOT NULL,
  text      TEXT NOT NULL,
  comment   TEXT NOT NULL DEFAULT '',
  relation  TEXT NOT NULL DEFAULT 'all'      -- связь детей: all | any
);
CREATE INDEX IF NOT EXISTS ix_pred_rec ON predicates(record_id, parent, seq);
CREATE TABLE IF NOT EXISTS functions (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  record_id TEXT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
  parent    INTEGER NOT NULL DEFAULT 0,
  seq       INTEGER NOT NULL,
  text      TEXT NOT NULL,
  comment   TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_fun_rec ON functions(record_id, parent, seq);
CREATE TABLE IF NOT EXISTS links (
  record_id TEXT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
  target_id TEXT NOT NULL,                   -- ID другой записи; висячие ссылки допустимы
  seq       INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (record_id, target_id)
);
CREATE TABLE IF NOT EXISTS audit (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  ts         TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  login      TEXT NOT NULL,
  action     TEXT NOT NULL,                  -- create | update | delete | login
  record_id  TEXT NOT NULL DEFAULT '',
  details    TEXT NOT NULL DEFAULT ''
);
`

// Open открывает (при необходимости создаёт) базу по пути path.
func Open(path string) (*Store, error) {
	db, err := sql.Open("sqlite", path+"?_pragma=foreign_keys(1)")
	if err != nil {
		return nil, err
	}
	// SQLite lower()/upper() работают только с ASCII — регистрируем свою функцию
	// нормализации регистра, корректную для кириллицы и любого Unicode.
	db.RegisterFunction("nlower", 1, func(s string) (string, error) {
		return strings.ToLower(s), nil
	})
	if _, err := db.Exec(schema); err != nil {
		db.Close()
		return nil, fmt.Errorf("инициализация схемы: %w", err)
	}
	return &Store{db: db}, nil
}

// Close закрывает базу.
func (s *Store) Close() error { return s.db.Close() }

// ---------- Пользователи ----------

// AddUser создаёт пользователя с паролем (bcrypt).
func (s *Store) AddUser(login, password string) error {
	h, err := hashPassword(password)
	if err != nil {
		return err
	}
	_, err = s.db.Exec(`INSERT INTO users(login, pass_hash) VALUES(?1, ?2)`, login, h)
	return translate(err)
}

// CheckAuth проверяет логин/пароль; при успехе пишет событие в аудит.
func (s *Store) CheckAuth(login, password string) error {
	var h string
	err := s.db.QueryRow(`SELECT pass_hash FROM users WHERE login=?1`, login).Scan(&h)
	if errors.Is(err, sql.ErrNoRows) {
		return ErrNotFound
	}
	if err != nil {
		return err
	}
	if !verifyPassword(h, password) {
		return errors.New("неверный пароль")
	}
	_, _ = s.db.Exec(`INSERT INTO audit(login, action, details) VALUES(?1,'login','')`, login)
	return nil
}

// HasUsers возвращает true, если в базе есть хотя бы один пользователь.
func (s *Store) HasUsers() (bool, error) {
	var n int
	err := s.db.QueryRow(`SELECT count(*) FROM users`).Scan(&n)
	return n > 0, err
}

// SetPassword меняет пароль пользователя.
func (s *Store) SetPassword(login, password string) error {
	h, err := hashPassword(password)
	if err != nil {
		return err
	}
	res, err := s.db.Exec(`UPDATE users SET pass_hash=?1 WHERE login=?2`, h, login)
	if err != nil {
		return err
	}
	if n, _ := res.RowsAffected(); n == 0 {
		return ErrNotFound
	}
	return nil
}

// ---------- Записи ----------

// SaveRecord создаёт или обновляет запись (upsert по ID), пишет аудит-событие.
func (s *Store) SaveRecord(login string, r *model.Record) error {
	if err := r.Validate(); err != nil {
		return err
	}
	tx, err := s.db.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()

	var existed bool
	err = tx.QueryRow(`SELECT 1 FROM records WHERE id=?1`, r.ID).Scan(&existed)
	if err != nil && !errors.Is(err, sql.ErrNoRows) {
		return err
	}
	existed = err == nil

	// имя уникально во всей базе — проверяем явно (COLLATE NOCASE)
	var otherID string
	err = tx.QueryRow(`SELECT id FROM records WHERE name=?1 AND id<>?2`, r.Name, r.ID).Scan(&otherID)
	if err != nil && !errors.Is(err, sql.ErrNoRows) {
		return err
	}
	if err == nil {
		return fmt.Errorf("%w: наименование уже используется записью %q", ErrExists, otherID)
	}

	if existed {
		if _, err := tx.Exec(`UPDATE records SET name=?1, comment=?2, func_mode=?3,
			updated_at=datetime('now','localtime') WHERE id=?4`,
			r.Name, r.Comment, r.FuncMode, r.ID); err != nil {
			return translate(err)
		}
		if _, err := tx.Exec(`DELETE FROM predicates WHERE record_id=?1`, r.ID); err != nil {
			return err
		}
		if _, err := tx.Exec(`DELETE FROM functions WHERE record_id=?1`, r.ID); err != nil {
			return err
		}
		if _, err := tx.Exec(`DELETE FROM links WHERE record_id=?1`, r.ID); err != nil {
			return err
		}
	} else {
		if _, err := tx.Exec(`INSERT INTO records(id, name, comment, func_mode) VALUES(?1,?2,?3,?4)`,
			r.ID, r.Name, r.Comment, r.FuncMode); err != nil {
			return translate(err)
		}
	}

	for _, p := range r.Predicates {
		if err := insertPredicate(tx, r.ID, 0, p); err != nil {
			return err
		}
	}
	for _, f := range r.Functions {
		if err := insertFunction(tx, r.ID, 0, f); err != nil {
			return err
		}
	}
	for i, l := range r.Links {
		if l == "" || l == r.ID {
			continue
		}
		if _, err := tx.Exec(`INSERT OR IGNORE INTO links(record_id, target_id, seq) VALUES(?1,?2,?3)`,
			r.ID, l, i); err != nil {
			return err
		}
	}

	action := "create"
	if existed {
		action = "update"
	}
	if _, err := tx.Exec(`INSERT INTO audit(login, action, record_id, details) VALUES(?1,?2,?3,?4)`,
		login, action, r.ID, r.Name); err != nil {
		return err
	}
	return tx.Commit()
}

func insertPredicate(tx *sql.Tx, recID string, parent int64, n model.TreeNode) error {
	res, err := tx.Exec(`INSERT INTO predicates(record_id, parent, seq, text, comment, relation)
		VALUES(?1,?2,?3,?4,?5,?6)`, recID, parent, n.Seq, n.Text, n.Comment, n.Relation)
	if err != nil {
		return err
	}
	id, _ := res.LastInsertId()
	for _, c := range n.Children {
		if err := insertPredicate(tx, recID, id, c); err != nil {
			return err
		}
	}
	return nil
}

func insertFunction(tx *sql.Tx, recID string, parent int64, n model.FuncNode) error {
	res, err := tx.Exec(`INSERT INTO functions(record_id, parent, seq, text, comment)
		VALUES(?1,?2,?3,?4,?5)`, recID, parent, n.Seq, n.Text, n.Comment)
	if err != nil {
		return err
	}
	id, _ := res.LastInsertId()
	for _, c := range n.Children {
		if err := insertFunction(tx, recID, id, c); err != nil {
			return err
		}
	}
	return nil
}

// DeleteRecord удаляет запись, пишет аудит-событие.
func (s *Store) DeleteRecord(login, id string) error {
	tx, err := s.db.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	res, err := tx.Exec(`DELETE FROM records WHERE id=?1`, id)
	if err != nil {
		return err
	}
	if n, _ := res.RowsAffected(); n == 0 {
		return ErrNotFound
	}
	if _, err := tx.Exec(`INSERT INTO audit(login, action, record_id, details) VALUES(?1,'delete',?2,'')`,
		login, id); err != nil {
		return err
	}
	return tx.Commit()
}

// GetRecord читает запись целиком, вычисляя предупреждения графа.
func (s *Store) GetRecord(id string) (*model.Record, error) {
	recs, err := s.queryRecords(`WHERE r.id=?1`, id)
	if err != nil {
		return nil, err
	}
	if len(recs) == 0 {
		return nil, ErrNotFound
	}
	s.annotate(recs)
	return recs[0], nil
}

// ListRecords возвращает все записи (для таблицы), отсортированные по имени.
func (s *Store) ListRecords() ([]*model.Record, error) {
	recs, err := s.queryRecords(`ORDER BY r.name COLLATE NOCASE`)
	if err != nil {
		return nil, err
	}
	s.annotate(recs)
	return recs, nil
}

// Search выполняет простой подстроковый поиск по всем строкам базы:
// наименования, ID, тексты предикатов и функций, комментарии (включая комментарии записей).
func (s *Store) Search(query string) ([]*model.Record, error) {
	q := strings.ToLower(strings.TrimSpace(query))
	if q == "" {
		return s.ListRecords()
	}
	// ищем ID записей, у которых хоть одна строка содержит запрос (без учёта регистра)
	const sqlSel = `SELECT DISTINCT id FROM (
		SELECT r.id AS id, r.id  AS t FROM records r
		UNION ALL SELECT r.id, r.name    FROM records r
		UNION ALL SELECT r.id, r.comment FROM records r
		UNION ALL SELECT p.record_id, p.text    FROM predicates p
		UNION ALL SELECT p.record_id, p.comment FROM predicates p
		UNION ALL SELECT f.record_id, f.text    FROM functions f
		UNION ALL SELECT f.record_id, f.comment FROM functions f
	) WHERE nlower(t) LIKE ?2 OR t LIKE ?1`
	rows, err := s.db.Query(sqlSel, "%"+q+"%", "%"+strings.ToLower(q)+"%")
	if err != nil {
		return nil, err
	}
	var ids []string
	for rows.Next() {
		var id string
		if err := rows.Scan(&id); err != nil {
			rows.Close()
			return nil, err
		}
		ids = append(ids, id)
	}
	rows.Close()
	out := make([]*model.Record, 0, len(ids))
	for _, id := range ids {
		r, err := s.GetRecord(id)
		if err != nil {
			if errors.Is(err, ErrNotFound) {
				continue
			}
			return nil, err
		}
		out = append(out, r)
	}
	sort.Slice(out, func(i, j int) bool {
		return strings.ToLower(out[i].Name) < strings.ToLower(out[j].Name)
	})
	return out, nil
}

func (s *Store) queryRecords(where string, args ...any) ([]*model.Record, error) {
	rows, err := s.db.Query(`SELECT r.id, r.name, r.comment, r.func_mode FROM records r `+where, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []*model.Record
	for rows.Next() {
		r := &model.Record{}
		if err := rows.Scan(&r.ID, &r.Name, &r.Comment, &r.FuncMode); err != nil {
			return nil, err
		}
		out = append(out, r)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	for _, r := range out {
		if err := s.loadParts(r); err != nil {
			return nil, err
		}
	}
	return out, nil
}

func (s *Store) loadParts(r *model.Record) error {
	preds, err := s.loadPredicatesAt(r.ID, 0)
	if err != nil {
		return err
	}
	r.Predicates = preds
	fns, err := s.loadFunctionsAt(r.ID, 0)
	if err != nil {
		return err
	}
	r.Functions = fns
	rows, err := s.db.Query(`SELECT target_id FROM links WHERE record_id=?1 ORDER BY seq`, r.ID)
	if err != nil {
		return err
	}
	defer rows.Close()
	for rows.Next() {
		var t string
		if err := rows.Scan(&t); err != nil {
			return err
		}
		r.Links = append(r.Links, t)
	}
	return rows.Err()
}

func (s *Store) loadPredicatesAt(recID string, parent int64) ([]model.TreeNode, error) {
	rows, err := s.db.Query(`SELECT id, seq, text, comment, relation FROM predicates
		WHERE record_id=?1 AND parent=?2 ORDER BY seq, id`, recID, parent)
	if err != nil {
		return nil, err
	}
	type row struct {
		id                      int64
		seq                     int
		text, comment, relation string
	}
	var rs []row
	for rows.Next() {
		var v row
		if err := rows.Scan(&v.id, &v.seq, &v.text, &v.comment, &v.relation); err != nil {
			rows.Close()
			return nil, err
		}
		rs = append(rs, v)
	}
	rows.Close()
	out := make([]model.TreeNode, 0, len(rs))
	for _, v := range rs {
		n := model.TreeNode{Text: v.text, Comment: v.comment, Relation: v.relation, Seq: v.seq}
		kids, err := s.loadPredicatesAt(recID, v.id)
		if err != nil {
			return nil, err
		}
		n.Children = kids
		out = append(out, n)
	}
	return out, nil
}

func (s *Store) loadChildrenFunctions(recID string) ([]model.FuncNode, error) {
	return s.loadFunctionsAt(recID, 0)
}

func (s *Store) loadFunctionsAt(recID string, parent int64) ([]model.FuncNode, error) {
	rows, err := s.db.Query(`SELECT id, seq, text, comment FROM functions
		WHERE record_id=?1 AND parent=?2 ORDER BY seq, id`, recID, parent)
	if err != nil {
		return nil, err
	}
	type row struct {
		id            int64
		seq           int
		text, comment string
	}
	var rs []row
	for rows.Next() {
		var v row
		if err := rows.Scan(&v.id, &v.seq, &v.text, &v.comment); err != nil {
			rows.Close()
			return nil, err
		}
		rs = append(rs, v)
	}
	rows.Close()
	out := make([]model.FuncNode, 0, len(rs))
	for _, v := range rs {
		n := model.FuncNode{Text: v.text, Comment: v.comment, Seq: v.seq}
		kids, err := s.loadFunctionsAt(recID, v.id)
		if err != nil {
			return nil, err
		}
		n.Children = kids
		out = append(out, n)
	}
	return out, nil
}

// ---------- Граф ссылок: циклы и висячие ссылки ----------

// graph строит adjacency-граф по всем записям.
func (s *Store) graph() (map[string][]string, map[string]bool, error) {
	adj := map[string][]string{}
	exists := map[string]bool{}
	rows, err := s.db.Query(`SELECT id FROM records`)
	if err != nil {
		return nil, nil, err
	}
	for rows.Next() {
		var id string
		if err := rows.Scan(&id); err != nil {
			rows.Close()
			return nil, nil, err
		}
		exists[id] = true
	}
	rows.Close()
	lrows, err := s.db.Query(`SELECT record_id, target_id FROM links`)
	if err != nil {
		return nil, nil, err
	}
	defer lrows.Close()
	for lrows.Next() {
		var a, b string
		if err := lrows.Scan(&a, &b); err != nil {
			return nil, nil, err
		}
		adj[a] = append(adj[a], b)
	}
	return adj, exists, nil
}

// annotate проставляет r.Cycle и r.MissingRefs для списка записей.
func (s *Store) annotate(recs []*model.Record) {
	adj, exists, err := s.graph()
	if err != nil || len(recs) == 0 {
		return
	}
	inCycle := findCyclicNodes(adj)
	for _, r := range recs {
		r.Cycle = inCycle[r.ID]
		for _, t := range r.Links {
			if !exists[t] {
				r.MissingRefs = append(r.MissingRefs, t)
			}
		}
	}
}

// findCyclicNodes — узлы, лежащие на каком-либо цикле (Tarjan SCC, размер > 1 или самопетля).
func findCyclicNodes(adj map[string][]string) map[string]bool {
	index := 0
	idx := map[string]int{}
	low := map[string]int{}
	onStack := map[string]bool{}
	var stack []string
	res := map[string]bool{}

	var strongConnect func(v string)
	strongConnect = func(v string) {
		idx[v] = index
		low[v] = index
		index++
		stack = append(stack, v)
		onStack[v] = true
		selfLoop := false
		for _, w := range adj[v] {
			if w == v {
				selfLoop = true
				continue
			}
			if _, seen := idx[w]; !seen {
				// w может быть висячей ссылкой — её в стек циклов не тащим, если её нет как вершины
				if _, isVertex := vertexSet(adj)[w]; !isVertex {
					continue
				}
				strongConnect(w)
				if low[w] < low[v] {
					low[v] = low[w]
				}
			} else if onStack[w] {
				if idx[w] < low[v] {
					low[v] = idx[w]
				}
			}
		}
		if low[v] == idx[v] {
			var comp []string
			for {
				w := stack[len(stack)-1]
				stack = stack[:len(stack)-1]
				onStack[w] = false
				comp = append(comp, w)
				if w == v {
					break
				}
			}
			if len(comp) > 1 || selfLoop {
				for _, w := range comp {
					res[w] = true
				}
				if selfLoop {
					res[v] = true
				}
			}
		}
	}

	vs := vertexSet(adj)
	for v := range vs {
		if _, seen := idx[v]; !seen {
			strongConnect(v)
		}
	}
	return res
}

func vertexSet(adj map[string][]string) map[string]bool {
	m := map[string]bool{}
	for a, bs := range adj {
		m[a] = true
		for _, b := range bs {
			m[b] = true
		}
	}
	return m
}

// FindCycle возвращает конкретный цикл (цепочку ID), проходящий через start,
// либо nil, если достижимого из start цикла нет. Используется кнопкой «показать цикл».
func (s *Store) FindCycle(start string) []string {
	adj, _, err := s.graph()
	if err != nil {
		return nil
	}
	var path []string
	inPath := map[string]bool{}
	var dfs func(v string) bool
	dfs = func(v string) bool {
		path = append(path, v)
		inPath[v] = true
		for _, w := range adj[v] {
			if w == start && len(path) > 0 {
				path = append(path, start)
				return true
			}
			if !inPath[w] {
				if dfs(w) {
					return true
				}
			}
		}
		path = path[:len(path)-1]
		inPath[v] = false
		return false
	}
	dfs(start)
	return path
}

// ---------- Аудит ----------

// AuditEvent — одна запись журнала аудита.
type AuditEvent struct {
	TS       string
	Login    string
	Action   string
	RecordID string
	Details  string
}

// AuditLog возвращает последние limit событий (новые сверху).
func (s *Store) AuditLog(limit int) ([]AuditEvent, error) {
	if limit <= 0 {
		limit = 1000
	}
	rows, err := s.db.Query(`SELECT ts, login, action, record_id, details FROM audit
		ORDER BY id DESC LIMIT ?1`, limit)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []AuditEvent
	for rows.Next() {
		var e AuditEvent
		if err := rows.Scan(&e.TS, &e.Login, &e.Action, &e.RecordID, &e.Details); err != nil {
			return nil, err
		}
		out = append(out, e)
	}
	return out, rows.Err()
}

// ---------- Утилиты ----------

func translate(err error) error {
	if err == nil {
		return nil
	}
	msg := err.Error()
	switch {
	case strings.Contains(msg, "UNIQUE"):
		return ErrExists
	default:
		return err
	}
}
