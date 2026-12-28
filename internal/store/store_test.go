package store

import (
	"errors"
	"testing"

	"records/internal/model"
)

func newTestStore(t *testing.T) *Store {
	t.Helper()
	s, err := Open(t.TempDir() + "/test.db")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { s.Close() })
	return s
}

func sampleRecord() *model.Record {
	return &model.Record{
		ID:      "residential_module",
		Name:    "Жилой модуль",
		Comment: "Единица расселения",
		Predicates: []model.TreeNode{
			{Text: "Является модулем", Relation: model.RelAll, Seq: 1},
			{Text: "Основным назначением имеет проживание людей", Relation: model.RelAll, Seq: 2},
			{Text: "Имеет производство благ", Relation: model.RelAll, Seq: 3,
				Children: []model.TreeNode{
					{Text: "для потребления людьми", Relation: model.RelAll, Seq: 1},
				}},
			{Text: "Имеет свою энергетику", Relation: model.RelAll, Seq: 4},
		},
		FuncMode: model.ModeSequential,
		Functions: []model.FuncNode{
			{Text: "Максимизация качества среды обитания", Seq: 1},
			{Text: "Максимизация обеспечения всем необходимым", Seq: 2},
			{Text: "Максимизация автономности снабжения", Seq: 3},
		},
		Links: []string{"module"},
	}
}

func TestSaveGetRoundtrip(t *testing.T) {
	s := newTestStore(t)
	r := sampleRecord()
	if err := s.SaveRecord("admin", r); err != nil {
		t.Fatal(err)
	}
	got, err := s.GetRecord("residential_module")
	if err != nil {
		t.Fatal(err)
	}
	if got.Name != r.Name || got.FuncMode != model.ModeSequential {
		t.Fatalf("поля записи не совпадают: %+v", got)
	}
	if len(got.Predicates) != 4 || got.Predicates[2].Seq != 3 {
		t.Fatalf("предикаты загружены неверно: %+v", got.Predicates)
	}
	if len(got.Predicates[2].Children) != 1 || got.Predicates[2].Children[0].Text != "для потребления людьми" {
		t.Fatalf("дети предиката потеряны: %+v", got.Predicates[2])
	}
	if len(got.Functions) != 3 || got.Functions[2].Seq != 3 {
		t.Fatalf("функции загружены неверно: %+v", got.Functions)
	}
	if len(got.Links) != 1 || got.Links[0] != "module" {
		t.Fatalf("ссылки потеряны: %v", got.Links)
	}
}

func TestUniqueIDAndName(t *testing.T) {
	s := newTestStore(t)
	if err := s.SaveRecord("admin", sampleRecord()); err != nil {
		t.Fatal(err)
	}
	dupID := sampleRecord()
	dupID.Name = "Другое имя"
	if err := s.SaveRecord("admin", dupID); err == nil {
		// upsert по ID допустим — проверяем уникальность имени на другом ID
	}
	dupName := sampleRecord()
	dupName.ID = "other_id"
	if err := s.SaveRecord("admin", dupName); !errors.Is(err, ErrExists) {
		t.Fatalf("ожидался ErrExists для дубликата имени, получено: %v", err)
	}
}

func TestUpdateReplacesTrees(t *testing.T) {
	s := newTestStore(t)
	r := sampleRecord()
	_ = s.SaveRecord("admin", r)
	r.Predicates = append(r.Predicates, model.TreeNode{Text: "Новый предикат", Relation: model.RelAny, Seq: 5})
	r.Links = nil
	if err := s.SaveRecord("admin", r); err != nil {
		t.Fatal(err)
	}
	got, _ := s.GetRecord(r.ID)
	if len(got.Predicates) != 5 {
		t.Fatalf("после обновления ожидалось 5 предикатов, получено %d", len(got.Predicates))
	}
	if len(got.Links) != 0 {
		t.Fatalf("ссылки должны были удалиться: %v", got.Links)
	}
	ev, _ := s.AuditLog(10)
	var hasUpdate bool
	for _, e := range ev {
		if e.Action == "update" && e.Login == "admin" {
			hasUpdate = true
		}
	}
	if !hasUpdate {
		t.Fatal("в аудите нет события update")
	}
}

func TestDeleteCascade(t *testing.T) {
	s := newTestStore(t)
	r := sampleRecord()
	_ = s.SaveRecord("admin", r)
	if err := s.DeleteRecord("admin", r.ID); err != nil {
		t.Fatal(err)
	}
	if _, err := s.GetRecord(r.ID); !errors.Is(err, ErrNotFound) {
		t.Fatalf("запись не удалена: %v", err)
	}
	// дочерние строки тоже должны исчезнуть
	var n int
	if err := s.db.QueryRow(`SELECT count(*) FROM predicates`).Scan(&n); err != nil {
		t.Fatal(err)
	}
	if n != 0 {
		t.Fatalf("каскадное удаление не сработало, осталось предикатов: %d", n)
	}
}

func TestCycleDetectionAndMissingRefs(t *testing.T) {
	s := newTestStore(t)
	a := &model.Record{ID: "a", Name: "A", FuncMode: model.ModeParallel,
		Predicates: []model.TreeNode{{Text: "p", Relation: model.RelAll, Seq: 1}}, Links: []string{"b"}}
	b := &model.Record{ID: "b", Name: "B", FuncMode: model.ModeParallel,
		Predicates: []model.TreeNode{{Text: "p", Relation: model.RelAll, Seq: 1}}, Links: []string{"c"}}
	c := &model.Record{ID: "c", Name: "C", FuncMode: model.ModeParallel,
		Predicates: []model.TreeNode{{Text: "p", Relation: model.RelAll, Seq: 1}}, Links: []string{"a", "ghost"}}
	for _, r := range []*model.Record{a, b, c} {
		if err := s.SaveRecord("admin", r); err != nil {
			t.Fatal(err)
		}
	}
	recs, _ := s.ListRecords()
	for _, r := range recs {
		if !r.Cycle {
			t.Fatalf("запись %s должна помечаться как циклическая", r.ID)
		}
	}
	gc, _ := s.GetRecord("c")
	if len(gc.MissingRefs) != 1 || gc.MissingRefs[0] != "ghost" {
		t.Fatalf("не обнаружена висячая ссылка: %v", gc.MissingRefs)
	}
	cyc := s.FindCycle("a")
	if len(cyc) < 2 || cyc[0] != "a" || cyc[len(cyc)-1] != "a" {
		t.Fatalf("FindCycle вернул не цикл: %v", cyc)
	}
	// запись вне цикла не помечается
	d := &model.Record{ID: "d", Name: "D", FuncMode: model.ModeParallel,
		Predicates: []model.TreeNode{{Text: "p", Relation: model.RelAll, Seq: 1}}}
	_ = s.SaveRecord("admin", d)
	gd, _ := s.GetRecord("d")
	if gd.Cycle {
		t.Fatal("запись без ссылок не должна помечаться циклом")
	}
}

func TestSearchAllFields(t *testing.T) {
	s := newTestStore(t)
	_ = s.SaveRecord("admin", sampleRecord())
	other := &model.Record{ID: "module", Name: "Модуль", Comment: "коммент про энерготику",
		FuncMode: model.ModeParallel,
		Predicates: []model.TreeNode{{Text: "часть системы", Relation: model.RelAll, Seq: 1}},
		Functions:  []model.FuncNode{{Text: "быть базовым", Seq: 1, Comment: "примечание функции"}}}
	_ = s.SaveRecord("admin", other)

	cases := map[string]string{ // запрос -> ожидаемый найденный ID
		"жилой":        "residential_module", // name
		"residential":  "residential_module", // id
		"энергетику":   "residential_module", // текст предиката
		"базовым":      "module",             // текст функции
		"примечание":   "module",             // комментарий функции
		"единица":      "residential_module", // комментарий записи
		"про энерго":   "module",             // комментарий записи
	}
	for q, want := range cases {
		res, err := s.Search(q)
		if err != nil {
			t.Fatal(err)
		}
		var found bool
		for _, r := range res {
			if r.ID == want {
				found = true
			}
		}
		if !found {
			t.Fatalf("поиск %q не нашёл %s (результатов: %d)", q, want, len(res))
		}
	}
	if res, _ := s.Search("несуществующееСлово"); len(res) != 0 {
		t.Fatalf("поиск должен возвращать пусто, получил %d", len(res))
	}
}

func TestAuth(t *testing.T) {
	s := newTestStore(t)
	has, _ := s.HasUsers()
	if has {
		t.Fatal("новая база не должна содержать пользователей")
	}
	if err := s.AddUser("Ivan", "secret123"); err != nil {
		t.Fatal(err)
	}
	if err := s.CheckAuth("ivan", "wrong"); err == nil {
		t.Fatal("неверный пароль принят")
	}
	if err := s.CheckAuth("Ivan", "secret123"); err != nil {
		t.Fatalf("правильный пароль отклонён: %v", err)
	}
	if err := s.AddUser("IVAN", "x"); !errors.Is(err, ErrExists) {
		t.Fatal("логин должен быть уникален без учёта регистра")
	}
	if err := s.SetPassword("Ivan", "newpass"); err != nil {
		t.Fatal(err)
	}
	if err := s.CheckAuth("Ivan", "newpass"); err != nil {
		t.Fatal("смена пароля не применилась")
	}
}

func TestValidate(t *testing.T) {
	r := sampleRecord()
	r.ID = ""
	if err := r.Validate(); err == nil {
		t.Fatal("пустой ID не отсеян")
	}
	r = sampleRecord()
	r.Predicates[0].Relation = "bogus"
	if err := r.Validate(); err == nil {
		t.Fatal("некорректный relation не отсеян")
	}
}
