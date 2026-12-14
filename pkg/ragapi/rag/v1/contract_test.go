package ragv1_test

import (
	"testing"

	"google.golang.org/protobuf/proto"

	ragv1 "github.com/ivanSaichkin/rag-movie-picker/pkg/ragapi/rag/v1"
)

func TestOptionalFieldPresence(t *testing.T) {
	request := &ragv1.RecommendRequest{
		Query:                "space",
		Strategy:             proto.String("bm25"),
		GenerateExplanations: proto.Bool(false),
		CandidateLimit:       proto.Uint32(30),
		Filters: &ragv1.Filters{
			MinRating: proto.Float64(0),
		},
	}
	data, err := proto.Marshal(request)
	if err != nil {
		t.Fatal(err)
	}
	var decoded ragv1.RecommendRequest
	if err := proto.Unmarshal(data, &decoded); err != nil {
		t.Fatal(err)
	}
	if decoded.Limit != nil {
		t.Fatal("omitted limit must stay absent")
	}
	if decoded.Strategy == nil || *decoded.Strategy != "bm25" {
		t.Fatal("explicit strategy must preserve presence")
	}
	if decoded.GenerateExplanations == nil || *decoded.GenerateExplanations {
		t.Fatal("explicit false generation flag must preserve presence")
	}
	if decoded.CandidateLimit == nil || *decoded.CandidateLimit != 30 {
		t.Fatal("candidate_limit must preserve presence")
	}
	if decoded.Filters.MinRating == nil || *decoded.Filters.MinRating != 0 {
		t.Fatal("explicit zero rating must preserve presence")
	}
	if decoded.Filters.YearFrom != nil {
		t.Fatal("omitted year must stay absent")
	}
}

func TestServiceContract(t *testing.T) {
	service := ragv1.File_rag_v1_rag_proto.Services().ByName("RagService")
	if service == nil || service.Methods().Len() != 4 {
		t.Fatal("expected Recommend, GetMovie, GetCatalog and InspectRecommendation")
	}
	for _, name := range []string{"Recommend", "GetMovie", "GetCatalog", "InspectRecommendation"} {
		found := false
		for i := 0; i < service.Methods().Len(); i++ {
			found = found || string(service.Methods().Get(i).Name()) == name
		}
		if !found {
			t.Fatalf("missing RPC %s", name)
		}
	}
}

func TestRankingDiagnostics(t *testing.T) {
	original := &ragv1.RequestDiagnostics{
		Ranking: &ragv1.RankingTrace{
			Version: "weighted-v1",
			Weights: map[string]float64{"exclusion": -0.2, "genre": 0},
			Pool: []*ragv1.CandidateScore{{
				MovieId: 17, InputRank: 1, Bm25Score: proto.Float64(0),
				Features: map[string]float64{"exclusion": 1}, FinalScore: -0.2,
			}},
		},
	}
	data, err := proto.Marshal(original)
	if err != nil {
		t.Fatal(err)
	}
	var decoded ragv1.RequestDiagnostics
	if err := proto.Unmarshal(data, &decoded); err != nil {
		t.Fatal(err)
	}
	if !proto.Equal(original, &decoded) {
		t.Fatalf("lost ranking diagnostics: %v", &decoded)
	}
}
