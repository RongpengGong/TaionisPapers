/* SQLite owns the FTS5 cursor and all tokenization. This adapter uses the
 * public extension API of the calling connection, never a second SQLite.
 * Output: (corpus rows, corpus tokens, full phrase frequency, stride), then a sorted
 * sequence of (rowid, phrase occurrences, row tokens), native endian.
 */
#include <sqlite3ext.h>
#include <stdint.h>
#include <string.h>

typedef struct {
    sqlite3_int64 rowid;
    int32_t hits, tokens;
} Posting;

typedef struct {
    int32_t rowid;
    uint16_t hits, tokens;
} Compact;

typedef struct {
    unsigned char *data;
    int used, limit, width;
    sqlite3_int64 frequency;
    const unsigned char *prior;
    int bytes, stride, mode;
    const sqlite3_api_routines *sql;
    const Fts5ExtensionApi *api;
    Fts5Context *fts;
    sqlite3 *db;
    sqlite3_stmt *sizes;
    void *lengths;
} Scan;

extern int pm_run_scan(void *, int);
extern int pm_length(void *, int64_t);

/* The Rust reader controls statement lifetime. Dispatch only through this
 * connection's extension vtable, including when SQLite is statically linked. */
int pm_size_open(Scan *s, const char *sql, int64_t id) {
    int rc = s->sql->prepare_v2(s->db, sql, -1, &s->sizes, NULL);
    if (!rc) rc = s->sql->bind_int64(s->sizes, 1, id);
    return rc;
}

int pm_size_step(Scan *s, int64_t *id, const unsigned char **bytes) {
    if (s->sql->step(s->sizes) != SQLITE_ROW ||
        s->sql->column_type(s->sizes, 1) != SQLITE_BLOB) return -1;
    *id = s->sql->column_int64(s->sizes, 0);
    *bytes = s->sql->column_blob(s->sizes, 1);
    return s->sql->column_bytes(s->sizes, 1);
}

void pm_size_close(Scan *s) {
    if (s->sizes) s->sql->finalize(s->sizes);
    s->sizes = NULL;
}

/* Use memcpy for possibly unaligned SQLite blobs. Never truncate an id,
 * occurrence count or document length. */
static Posting unpack(const unsigned char *src, int width) {
    if (width == sizeof(Compact)) {
        Compact c;
        memcpy(&c, src, sizeof(c));
        return (Posting){c.rowid, c.hits, c.tokens};
    }
    Posting p;
    memcpy(&p, src, sizeof(p));
    return p;
}

static int append(Scan *s, Posting p) {
    unsigned char *start = s->data + 32;
    if (s->width == sizeof(Compact) &&
        (p.rowid < INT32_MIN || p.rowid > INT32_MAX || p.hits > UINT16_MAX || p.tokens > UINT16_MAX)) {
        if (s->used >= (s->limit - 32) / 16) return SQLITE_TOOBIG;
        /* Expand backwards inside the existing reservation, once per list. */
        for (int i = s->used; i-- > 0;) {
            Posting item = unpack(start + i * 8, 8);
            memcpy(start + i * 16, &item, 16);
        }
        s->width = 16;
    }
    if (s->used >= (s->limit - 32) / s->width) return SQLITE_TOOBIG;
    unsigned char *out = start + s->used * s->width;
    if (s->width == sizeof(Compact)) {
        Compact c = {(int32_t)p.rowid, (uint16_t)p.hits, (uint16_t)p.tokens};
        memcpy(out, &c, sizeof(c));
    } else {
        memcpy(out, &p, sizeof(p));
    }
    s->used++;
    return SQLITE_OK;
}

static int collect(const Fts5ExtensionApi *api, Fts5Context *fts, void *arg) {
    Scan *s = (Scan *)arg;
    /* A prior posting list can supply lengths from this same snapshot.
     * For intersections skip rows outside the smaller list, while still
     * counting every occurrence toward the global document frequency. */
    sqlite3_int64 id = api->xRowid(fts);
    s->frequency++;
    int tokens = 0, found = 0;
    while (s->bytes) {
        Posting prior = {0};
        if (s->mode == 3) memcpy(&prior.rowid, s->prior, 8);
        else prior = unpack(s->prior, s->stride);
        if (prior.rowid > id) break;
        if (prior.rowid == id) {
            found = 1;
            tokens = prior.tokens;
        }
        s->prior += s->stride;
        s->bytes -= s->stride;
        if (found) break;
    }
    if (s->mode >= 2 && !found) return SQLITE_OK;
    Posting p = {id, 0, tokens};
    int rc = api->xInstCount(fts, &p.hits);
    if (!rc && !tokens) {
        p.tokens = pm_length(s->lengths, id);
        if (p.tokens < p.hits || !p.tokens) rc = api->xColumnSize(fts, -1, &p.tokens);
    }
    if (rc) return rc;
    if (p.hits <= 0 || p.tokens < p.hits) return SQLITE_ERROR;
    return append(s, p);
}

int pm_visit(Scan *s, void *cursor) {
    s->lengths = cursor;
    return s->api->xQueryPhrase(s->fts, 0, s, collect);
}

static void postings(const Fts5ExtensionApi *api, Fts5Context *fts,
                     sqlite3_context *ctx, int argc, sqlite3_value **argv) {
    const sqlite3_api_routines *sql = api->xUserData(fts);
    if (argc != 3 || api->xPhraseCount(fts) != 1 || sizeof(Posting) != 16 || sizeof(Compact) != 8) return;
    int limit = sql->value_int(argv[0]);
    if (limit < 40 || limit > 32 * 1024 * 1024) return;
    sqlite3_int64 header[4] = {0};
    int rc = api->xRowCount(fts, &header[0]);
    if (!rc) rc = api->xColumnTotalSize(fts, -1, &header[1]);
    if (rc) {
        sql->result_error_code(ctx, rc);
        return;
    }

    if (header[0] <= 0) return;
    int mode = sql->value_int(argv[1]);
    if (mode < 0 || mode > 3) return;
    Scan s = {.limit=limit, .width=8, .mode=mode, .stride=8};
    if (mode) {
        if (sql->value_type(argv[2]) != SQLITE_BLOB) return;
        s.prior = sql->value_blob(argv[2]);
        s.bytes = sql->value_bytes(argv[2]);
        /* 1: length hints, 2: intersect postings, 3: sorted rowids. */
        if (!s.prior) return;
        if (mode != 3) {
            sqlite3_int64 stride;
            if (s.bytes < 40 || memcmp(s.prior, header, 16)) return;
            memcpy(&stride, s.prior + 24, 8);
            if (stride != 8 && stride != 16) return;
            s.stride = (int)stride;
            s.bytes -= sizeof(header);
            s.prior += sizeof(header);
        }
        if (s.bytes % s.stride) return;
    }
    /* Each row contributes at most one posting. Reserve once and touch
     * only the matching prefix. Growing a large buffer repeatedly can
     * leave many freed regions resident in the macOS allocator. */
    if (header[0] < (s.limit - 32) / 16) s.limit = (int)header[0] * 16 + 32;
    if (s.mode >= 2 && s.bytes / s.stride < (s.limit - 32) / 16)
        s.limit = s.bytes / s.stride * 16 + 32;
    s.data = sql->malloc64(s.limit);
    if (!s.data) return;
    s.db = sql->context_db_handle(ctx);
    s.sql = sql;
    s.api = api;
    s.fts = fts;
    rc = pm_run_scan(&s, api->xColumnCount(fts) == 5 && header[0] >= 1024);
    if (rc || !s.frequency) {
        sql->free(s.data);
        /* SQL NULL asks the caller to use ordinary FTS5 ranking. */
        if (rc && rc != SQLITE_TOOBIG) sql->result_error_code(ctx, rc);
        return;
    }
    header[2] = s.frequency;
    header[3] = s.width;
    memcpy(s.data, header, sizeof(header));
    sql->result_blob64(ctx, s.data, 32 + s.used * s.width, sql->free);
}

/* No process-global sqlite3_api pointer. Each reader retains its own API. */
int papermap_install_fts(sqlite3 *db, const sqlite3_api_routines *sql) {
    /* FTS5 trigram and the pointer binding API must both be available. */
    if (sql->libversion_number() < 3034000) return SQLITE_ERROR;
    sqlite3_stmt *stmt = NULL;
    fts5_api *fts = NULL;
    int rc = sql->prepare_v2(db, "SELECT fts5(?1)", -1, &stmt, NULL);
    if (rc) return rc;
    rc = sql->bind_pointer(stmt, 1, &fts, "fts5_api_ptr", NULL);
    if (!rc) rc = sql->step(stmt);
    int end = sql->finalize(stmt);
    if (end) return end;
    if (rc != SQLITE_ROW || !fts || fts->iVersion < 2) return SQLITE_ERROR;
    return fts->xCreateFunction(fts, "papermap_postings_v1", (void *)sql, postings, NULL);
}
