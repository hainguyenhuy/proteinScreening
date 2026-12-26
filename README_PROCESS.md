This is the design of a Harness Agent that uses recursive self-improvement (RSI) to discover hidden protein functions. The agent combines a multi-evidence graph with a harness that guides its investigation. It uses two loops of RSI to improve both the current investigation and future investigations.  The input of the system is a protein with amino acid sequence. The output are the possible functions of the protein (protein moonlight). 


Overall idea: Throughout the process, the agent will update its harness overtime through feedback from reviewers and the Reflector Agent. The agent will also update its evidence graph with new observations and evidence found during the investigation. Each Harness includes:

- Prompt: Defines the agent's role, objectives, and overall behavior.
- Guardrails: Defines rules and constraints the agent must follow.
- Memory:	Stores knowledge and facts that support reasoning.	
- Tool Guidance:	Instructs the agent when and how to use available tools.
- Skills:	Reusable instructions for performing specialized tasks.
- Scripts:	Executable code that automates specific operations.	A Python function that calculates net revenue.
- Plugins:	Runtime mechanisms that automatically monitor, modify, or enforce agent behavior.

ALL the component in Harness could be updated if needed. In this version, only the Explorer Agent's harness will be updated. 


The **evidence graph** records what the biology knowledge that the Explorer Agent has found. The **harness** guides how it searches for evidence and checks claims. **Recursive self-improvement (RSI)** happens in two loops for improving the agent's performance. Reviewers help the Explorer revise its harness during a task. The Reflector combine with the useful groundtruth and publications to have experience for future observations. The task in here mean the observation of a new protein. The task is to find the possible functions of the given protein (protein moonlight).




## Loop 1 — Autonomous Graph Self-Improvement

1. **Starting.** The Explorer receives task `T` and the current Harness `H_t`. It uses the graph and tool results from this protein to guide its search. Each task starts from a copy of the selected Harness template. Only the three reviewers receive experience from previous tasks. They can turn a relevant lesson into a Harness edit for the Chair to adopt.

2. **Build the multi-evidence graph.** Each round, the Explorer with the current Harness `H_t` uses three groups of tools to expand and connect the evidence, then build a multi-evidence graph. The graph has three layers of graphs, each representing a different type of evidence.:

   - **Molecular evidence**: Explain the molecular feature of the given protein, including amino acid sequence, 3D structure, amino acid properties and other molecular, protein features. 
   - **Relational evidence**: Explain the protein connections with other proteins, DNA, RNA, pathways and other biological processes.
   - **Conditional evidence**: Explain the conditions under which the protein is observed, including organism, cell type, subcellular location, and other conditions.

   Only the Explorer expands the **multi-evidence graph**. It carries the graph into the next round and uses the Harness adopted by the reviewers to guide the next search. The reviewers update only the Explorer's Harness. The Reflector does not participate in Loop 1.

3. **Investigate the graph** The Executor then observe the multi-evidence graph and carries out the task to figure out the possible protein functions and the conditions under which each function may occur. 


   Note: All the actions (every single action lead to the output), output of the Explorer and Executor are recorded in a log file for review. 

4. **Review the reasoning and the biology.** The Agent Domain Reviewer checks every detailed actions of Explorer and Executor leading to the final conclusion, and based on it's Agent Domain Knowledge to justify if the actions smart, meaningful and reasonable to get the conclusion, then propose the update Harness to improve the next round of investigation. The Bio Domain Reviewer will look at the biology knoledge, list of actions of these agents to lead to the final conclusion and check whether the conclusion is biologically reasonable, then propose the update Harness to improve the next round of investigation. The Chair Reviewer will combine the Agent Domain Reviewer and Bio Domain Reviewer feedback and Harness to propose the final update Harness to improve the next round of investigation. The Chair’s feedback guides changes to the Explorer’s harness. The adopted version, `H_{t+1}`, guides the next round. After `k` rounds, the Chair reports the proposed function and the conditions under which it may occur.

   The Bio Domain Reviewer, Agent Domain Reviewer and Chair Reviewer will also receive the experience file of the previous T-1 tasks from the Reflector Agent to help them review the current task.



## Loop 2 — Improve future investigations

After the Chair issues the final report at round `k`, the **Reflector Agent** compares it with ground truth and scientific publications about the protein. It reviews every Explorer and Executor action, the cumulative graph and its round-by-round builds, the decisions of all three reviewers, and the adopted Harness changes. It writes one entry to **Improvement Library `R`** with reusable Harness components, insights, evidence and lessons. On future tasks the three reviewers use that experience to refine the Explorer's Harness.

## Example — Why cell type matters

Suppose one study places protein P in the nucleus of cell type A. Another links P to an RNA-processing complex in cell type B.

- **First pass.** The Explorer suggests that P helps process nuclear RNA in cell type A.
- **Review and revision.** The Bio Domain Reviewer flags the mismatch. The revised harness prompts the Explorer to look for RNA-processing evidence in A. If none turns up, the Chair reports nuclear localization in A and leaves the proposed function there unconfirmed.
- **Next task.** The reviewers find the Reflector's reusable check in `R`. If the Chair adopts it, the Explorer receives the cell-type check in the next Harness and applies it when combining observations.

