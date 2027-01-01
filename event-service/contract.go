package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"github.com/santhosh-tekuri/jsonschema/v6"
	"go.yaml.in/yaml/v3"
)

// Contract knows every topic, its events and their format, all from contracts/events.asyncapi.yaml. So a new event needs a
// change of the contract, and none of this program.
type Contract struct {
	topics map[string]map[string]*jsonschema.Schema // topic -> type of the event -> its format
}

// Event is one message that has the right format.
type Event struct {
	Source, ID, Type       string
	At                     time.Time // when it happened, not when it arrived
	IncidentID, ProposalID *string   // nil: it is not about one
	JSON                   []byte    // everything, as it came
}

func LoadContract(file string) (*Contract, error) {
	path, err := filepath.Abs(file)
	if err != nil {
		return nil, err
	}
	text, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var all any
	var doc struct {
		Channels map[string]struct {
			Address  string
			Messages map[string]any
		}
		Components struct {
			Messages map[string]struct{ Name string }
		}
	}
	if err := errors.Join(yaml.Unmarshal(text, &all), yaml.Unmarshal(text, &doc)); err != nil {
		return nil, err
	}
	asJSON, err := json.Marshal(all)
	if err != nil {
		return nil, err
	}
	schemas, err := jsonschema.UnmarshalJSON(bytes.NewReader(asJSON))
	if err != nil {
		return nil, err
	}

	compiler := jsonschema.NewCompiler()
	compiler.DefaultDraft(jsonschema.Draft2020)
	compiler.AssertFormat() // otherwise a wrong date or ID would be fine
	here := "file://" + filepath.ToSlash(path)
	if err := compiler.AddResource(here, schemas); err != nil {
		return nil, err
	}
	c := &Contract{topics: map[string]map[string]*jsonschema.Schema{}}
	for _, channel := range doc.Channels {
		if strings.Contains(channel.Address, "{") {
			continue // the topics for failed messages. We write them and never read them
		}
		types := map[string]*jsonschema.Schema{}
		for name := range channel.Messages {
			if types[doc.Components.Messages[name].Name], err = compiler.Compile(here + "#/components/messages/" + name + "/payload"); err != nil {
				return nil, err
			}
		}
		c.topics[channel.Address] = types
	}
	return c, nil
}

// Topics gives the names of all topics that we read.
func (c *Contract) Topics() []string {
	var names []string
	for name := range c.topics {
		names = append(names, name)
	}
	slices.Sort(names)
	return names
}

// Read checks a message. An error means that this message is wrong, and it will be wrong each time.
func (c *Contract) Read(topic string, value []byte) (Event, error) {
	doc, err := jsonschema.UnmarshalJSON(bytes.NewReader(value))
	if err != nil {
		return Event{}, errors.New("this is not JSON")
	}
	fields, _ := doc.(map[string]any)
	kind, _ := fields["type"].(string)
	format, ok := c.topics[topic][kind]
	if !ok {
		return Event{}, fmt.Errorf("%s has no events of the type %.100q", topic, kind)
	}
	if err := format.Validate(doc); err != nil {
		return Event{}, errors.New("wrong format: " + inOneLine(err))
	}
	var e struct {
		Source, ID, Type string
		Time             time.Time
		Data             struct {
			IncidentID *string `json:"incident_id"`
			ProposalID *string `json:"proposal_id"`
		}
	}
	if err := json.Unmarshal(value, &e); err != nil {
		return Event{}, fmt.Errorf("wrong format: %w", err)
	}
	return Event{Source: e.Source, ID: e.ID, Type: e.Type, At: e.Time.UTC(),
		IncidentID: e.Data.IncidentID, ProposalID: e.Data.ProposalID, JSON: value}, nil
}

// inOneLine leaves out the first line, which only has the name of our file.
func inOneLine(err error) string {
	_, problems, _ := strings.Cut(err.Error(), "\n")
	return strings.Join(strings.Fields(problems), " ")
}
