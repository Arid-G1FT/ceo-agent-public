// @vitest-environment jsdom
import {fireEvent, render, screen} from '@testing-library/react';
import {expect,it} from 'vitest';
import {RoundReceiptTrail, type Receipt} from './RoundReceiptTrail';
const recorded:Receipt={status:'RECORDED',reason:'HOST_CLAIM',ref:'receipt-1'};
const missing:Receipt={status:'MISSING',reason:'NO_START_RECEIPT'};
it('opens a missing start in the actual brief component and separates final owner acceptance',()=>{
  render(<RoundReceiptTrail titles={{t1:'模块 A'}} trail={{schema:1,project_id:'project-a',iteration_id:'r1',intent:recorded,approval:recorded,
    orders:[{task_id:'t1',attempt_id:'a1',steps:{dispatch:recorded,claim:recorded,start:missing,submission:{status:'MISSING',reason:'NO_SUBMISSION'},
    independent_review:{status:'MISSING',reason:'NO_INDEPENDENT_REVIEW'}},first_gap:'start'}],
    owner_acceptance:{status:'UNVERIFIED',reason:'NO_USER_ACCEPTANCE_SOURCE'}}}/>);
  fireEvent.click(screen.getByText('从目标到验收：本轮回执'));
  expect(screen.getByText('第一处待核对：实际开工')).toBeTruthy();
  expect(screen.getByText(/没有明确开工回执/)).toBeTruthy();
  expect(screen.getByText(/没有用户验收凭据/)).toBeTruthy();
});
it('explains why an ambiguous approval cannot be attributed to the first round',()=>{
  const unknown:Receipt={status:'UNVERIFIED',reason:'ROUND_ID_UNAVAILABLE',ref:null};
  const {container}=render(<RoundReceiptTrail titles={{}} trail={{schema:1,project_id:'project-a',iteration_id:null,
    intent:recorded,approval:unknown,orders:[],owner_acceptance:{status:'UNVERIFIED',reason:'NO_USER_ACCEPTANCE_SOURCE'}}}/>);
  expect(container.textContent).toContain('范围批准：未核实：轮次编号缺失或无效，无法确认是否属于本轮');
});
it('marks an approval with no verification time as unverified',()=>{
  const approval:Receipt={status:'UNVERIFIED',reason:'APPROVAL_TIME_UNAVAILABLE',ref:null};
  const {container}=render(<RoundReceiptTrail titles={{}} trail={{schema:1,project_id:'project-a',iteration_id:null,
    intent:recorded,approval,orders:[],owner_acceptance:{status:'UNVERIFIED',reason:'NO_USER_ACCEPTANCE_SOURCE'}}}/>);
  expect(container.textContent).toContain('范围批准：未核实：批准回执核验时间不可用');
});
